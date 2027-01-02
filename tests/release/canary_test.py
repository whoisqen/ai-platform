#!/usr/bin/env python3
"""Canary split, conversation stickiness, the metric verdict and the share promotion script."""

import json
import os
import pathlib
import random
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import uuid

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
CHART = ROOT / "apps" / "gateway" / "chart"
CANARY = ROOT / "apps" / "gateway" / "canary.yaml"
VECTORS = ROOT / "apps" / "mcp-servers" / "internal" / "release" / "testdata" / "vectors.json"
sys.path.insert(0, str(ROOT / "scripts" / "models"))
import canary  # noqa: E402
import rollback  # noqa: E402

# The candidate is whatever scripts/models/deploy-candidate.sh put into canary.yaml.
STABLE, NEW = "local-simulator", yaml.safe_load(CANARY.read_text(encoding="utf-8"))["canary"]["candidate"]


def render(*extra):
    args = ["helm", "template", "gateway", str(CHART)]
    for name in (CHART / "values.yaml", CHART / "values-local.yaml", ROOT / "apps" / "gateway" / "routes.yaml", *extra):
        args += ["-f", str(name)]
    result = subprocess.run(args, capture_output=True, encoding="utf-8", check=False)
    if result.returncode:
        raise AssertionError(result.stderr)
    return [d for d in yaml.safe_load_all(result.stdout) if d]


def canary_render(share, **values):
    with tempfile.NamedTemporaryFile("w", suffix=".yaml") as override:
        override.write(yaml.safe_dump({"canary": {"share": share}, **values}))
        override.flush()
        return render(CANARY, override.name)


def route(objects, model, headers):
    """Gateway API precedence: the matching rule with the most header matches wins."""
    headers = {"x-ai-eg-model": model, "content-type": "application/json", **headers}
    found = []
    for obj in objects:
        if obj["kind"] != "AIGatewayRoute":
            continue
        for rule in obj["spec"]["rules"]:
            for match in rule["matches"]:
                wanted = match["headers"]
                if all(
                    h["name"] in headers
                    and (re.fullmatch(h["value"], headers[h["name"]]) if h["type"] == "RegularExpression" else h["value"] == headers[h["name"]])
                    for h in wanted
                ):
                    (backend,) = rule["backendRefs"]
                    found.append((len(wanted), backend["name"], backend.get("modelNameOverride")))
    best = max(n for n, *_ in found)
    (winner,) = {(name, override) for n, name, override in found if n == best}
    return winner


class SplitTest(unittest.TestCase):
    def setUp(self):
        self.base = render()

    def served(self, share, conversation=None):
        headers = {} if conversation is None else {"x-conversation-id": conversation}
        return route(self.base + canary_render(share), STABLE, headers)[0]

    def test_ten_percent_of_a_thousand_conversations(self):
        objects = self.base + canary_render(10)
        generator = random.Random(8)
        ids = [str(uuid.UUID(int=generator.getrandbits(128), version=4)) for _ in range(1000)]
        new = sum(route(objects, STABLE, {"x-conversation-id": i})[0] == NEW for i in ids)
        self.assertTrue(80 <= new <= 120, new)

    def test_a_conversation_keeps_its_version(self):
        objects = self.base + canary_render(10)
        for conversation in (str(uuid.uuid4()) for _ in range(50)):
            seen = {route(objects, STABLE, {"x-conversation-id": conversation}) for _ in range(3)}
            self.assertEqual(len(seen), 1)

    def test_shared_vectors(self):
        for vector in json.loads(VECTORS.read_text(encoding="utf-8")):
            with self.subTest(id=vector["id"]):
                self.assertEqual(self.served(10, vector["id"] or None), NEW if vector["share10"] else STABLE)

    def test_share_zero_and_hundred(self):
        last = "6f1c2a8e-0b7d-4f43-9a51-2d9c4e7b1a00"
        self.assertEqual(self.served(0, last), STABLE)
        self.assertEqual(self.served(100, last), NEW)
        self.assertEqual(self.served(100), NEW)

    def test_the_new_version_gets_its_own_model_name(self):
        winner = route(self.base + canary_render(100), STABLE, {})
        self.assertEqual(winner, (NEW, NEW))

    def test_the_new_version_is_reachable_at_share_zero(self):
        self.assertEqual(route(self.base + canary_render(0), NEW, {})[0], NEW)

    def test_canary_routes_wait_as_long_as_the_stable_ones(self):
        limit = yaml.safe_load((ROOT / "apps" / "gateway" / "limits.yaml").read_text())["request"]["timeout"]
        for share in (0, 10, 100):
            for obj in canary_render(share):
                if obj["kind"] == "AIGatewayRoute":
                    for rule in obj["spec"]["rules"]:
                        self.assertEqual(rule["timeouts"]["request"], limit, (share, obj["metadata"]["name"]))

    def test_only_known_shares_render(self):
        with self.assertRaises(AssertionError):
            canary_render(50)

    def test_canary_render_holds_no_gateway_objects(self):
        kinds = {d["kind"] for d in canary_render(10)}
        self.assertEqual(kinds, {"AIGatewayRoute", "AIServiceBackend", "Backend", "NetworkPolicy"})
        self.assertNotIn("models", [d["metadata"]["name"] for d in canary_render(10)])


class AuthTest(unittest.TestCase):
    AUTH = {"auth": {"enabled": True, "issuer": ""}}

    def test_the_canary_render_holds_no_token_policy(self):
        kinds = {d["kind"] for d in canary_render(0, **self.AUTH)}
        self.assertNotIn("SecurityPolicy", kinds)
        self.assertNotIn("EnvoyExtensionPolicy", kinds)

    def test_traffic_is_refused_while_the_route_lacks_the_department_settings(self):
        with self.assertRaisesRegex(AssertionError, "auth"):
            canary_render(10, **self.AUTH)


def metrics(requests=500, errors=0.0, stable_errors=0.0, p95=800.0, slo=1000.0):
    return {"requests": requests, "error_ratio": errors, "stable_error_ratio": stable_errors, "latency_ms": p95, "slo_ms": slo}


class VerdictTest(unittest.TestCase):
    def test_healthy_canary_is_promoted_after_a_working_day(self):
        self.assertEqual(canary.verdict(metrics(), hours=8), ("promote", "healthy"))
        self.assertEqual(canary.verdict(metrics(), hours=7), ("wait", "window-open"))

    def test_errors_and_latency_roll_back_at_once(self):
        self.assertEqual(canary.verdict(metrics(errors=0.2), hours=0), ("rollback", "error-ratio"))
        self.assertEqual(canary.verdict(metrics(p95=1500), hours=0), ("rollback", "latency"))

    def test_a_missing_series_does_not_hide_the_other_breach(self):
        # A version that fails every request has no latency series at all.
        self.assertEqual(canary.verdict(metrics(errors=1.0, p95=None), hours=0), ("rollback", "error-ratio"))
        self.assertEqual(canary.verdict(metrics(errors=None, p95=1500), hours=0), ("rollback", "latency"))

    def test_errors_shared_with_the_previous_version_do_not_roll_back(self):
        self.assertEqual(canary.verdict(metrics(errors=0.2, stable_errors=0.2), hours=8), ("extend", "stable-errors"))

    def test_little_traffic_extends_instead_of_passing(self):
        self.assertEqual(canary.verdict(metrics(requests=10), hours=8), ("extend", "low-traffic"))

    def test_missing_metrics_never_pass(self):
        self.assertEqual(canary.verdict(metrics(errors=None), hours=8), ("extend", "no-data"))


class ScriptRepo:
    """A copy of the repository files with a local remote and a fake gh."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        base = pathlib.Path(directory.name)
        self.repo, remote, tools = base / "repo", base / "remote.git", base / "bin"
        for name in self.FILES:
            target = self.repo / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / name, target)
        tools.mkdir()
        self.log = base / "gh.log"
        (tools / "gh").write_text(f'#!/bin/sh\necho "$@" >>"{self.log}"\n')
        (tools / "gh").chmod(0o755)
        self.env = {**os.environ, "PATH": f"{tools}:{os.environ['PATH']}", "GIT_CONFIG_GLOBAL": os.devnull,
                    "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
                    "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}
        self.git("init", "-q", "--bare", "-b", "main", str(remote), cwd=base)
        self.git("init", "-q", "-b", "main")
        self.git("add", ".")
        self.git("commit", "-qm", "base")
        self.git("remote", "add", "origin", str(remote))
        self.git("push", "-q", "origin", "main")

    def commit(self, name, old, new):
        path = self.repo / name
        path.write_text(path.read_text(encoding="utf-8").replace(old, new), encoding="utf-8")
        self.git("commit", "-q", "-am", new)
        self.git("push", "-q", "origin", "main")

    def run_script(self, script, *args):
        return subprocess.run(["bash", f"scripts/models/{script}", *args], cwd=self.repo, env=self.env, capture_output=True, encoding="utf-8")

    def git(self, *args, cwd=None):
        return subprocess.run(["git", *args], cwd=cwd or self.repo, env=self.env, check=True, capture_output=True, encoding="utf-8").stdout



class PromoteTest(ScriptRepo, unittest.TestCase):
    FILES = ("scripts/models/promote.sh", "apps/gateway/canary.yaml", "clusters/local/apps/local-simulator.yaml")

    def promote(self, step):
        return self.run_script("promote.sh", step)

    def values(self):
        share = yaml.safe_load((self.repo / self.FILES[1]).read_text())["canary"]["share"]
        app = yaml.safe_load((self.repo / self.FILES[2]).read_text())
        return share, app["spec"]["source"]["helm"]["valuesObject"]["canaryHold"]

    def test_start_opens_a_pull_request_with_the_hold(self):
        result = self.promote("10")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.values(), (10, True))
        self.assertIn("pr create", self.log.read_text())
        self.assertIn("refs/heads/release/canary-10", self.git("ls-remote", "origin"))
        self.assertEqual(self.git("rev-parse", "--abbrev-ref", "HEAD").strip(), "release/canary-10")

    def test_main_is_not_changed(self):
        before = self.git("rev-parse", "main")
        self.promote("10")
        self.assertEqual(self.git("rev-parse", "main"), before)

    def test_the_hold_is_not_released_in_the_middle_of_the_canary(self):
        path = self.repo / "apps" / "gateway" / "canary.yaml"
        path.write_text(path.read_text(encoding="utf-8").replace("share: 0", "share: 10"), encoding="utf-8")
        self.git("commit", "-q", "-am", "share 10")
        self.git("push", "-q", "origin", "main")
        result = self.promote("end")
        self.assertEqual(result.returncode, 1)
        self.assertIn("share is 10", result.stderr)
        self.assertEqual(self.git("branch", "--list", "release/*").strip(), "")

    def test_unknown_step_changes_nothing(self):
        result = self.promote("50")
        self.assertEqual(result.returncode, 2)
        self.assertEqual(self.values(), (0, False))
        self.assertFalse(self.log.exists())


class DeployCandidateTest(ScriptRepo, unittest.TestCase):
    """deploy-candidate.sh adds the second release before promote.sh 10 starts the canary."""

    CANARY_NAME = "apps/gateway/canary.yaml"
    STABLE_NAME = "clusters/local/apps/local-simulator.yaml"
    NEXT_NAME = "clusters/local/apps/local-simulator-next.yaml"
    FILES = ("scripts/models/deploy-candidate.sh", "scripts/models/promote.sh", CANARY_NAME, STABLE_NAME, NEXT_NAME,
             "serving/catalog/local/local-simulator.yaml", "serving/catalog/local/local-simulator-next.yaml")

    def setUp(self):
        super().setUp()
        record = (self.repo / "serving/catalog/local/local-simulator-next.yaml").read_text(encoding="utf-8")
        (self.repo / "serving/catalog/local/demo-v2.yaml").write_text(record.replace("name: local-simulator-next", "name: demo-v2"), encoding="utf-8")
        self.git("add", ".")
        self.git("commit", "-qm", "record")
        self.git("push", "-q", "origin", "main")

    def load(self, name):
        return yaml.safe_load((self.repo / name).read_text(encoding="utf-8"))

    def hold(self):
        return self.load(self.STABLE_NAME)["spec"]["source"]["helm"]["valuesObject"]["canaryHold"]

    def deploy(self, *args):
        return self.run_script("deploy-candidate.sh", *args)

    def test_a_new_release_is_created_routed_and_the_previous_one_held(self):
        result = self.deploy("demo-v2")
        self.assertEqual(result.returncode, 0, result.stderr)
        app, model = self.load("clusters/local/apps/demo-v2.yaml"), self.load(self.NEXT_NAME)
        model["metadata"]["name"] = "demo-v2"
        model["spec"]["source"]["helm"]["valueFiles"] = ["values.yaml", "../catalog/local/demo-v2.yaml"]
        self.assertEqual(app, model)
        self.assertEqual(self.load(self.CANARY_NAME)["canary"], {"stable": STABLE, "candidate": "demo-v2", "namespace": "models", "share": 0})
        self.assertIs(self.hold(), True)
        self.assertIn("pr create", self.log.read_text())
        self.assertIn("refs/heads/release/candidate-demo-v2", self.git("ls-remote", "origin"))
        self.assertEqual(self.git("status", "--porcelain").strip(), "")

    def test_an_existing_release_is_kept_as_it_is(self):
        self.commit(self.CANARY_NAME, "candidate: local-simulator-next", "candidate: other")
        before = (self.repo / self.NEXT_NAME).read_bytes()
        result = self.deploy("local-simulator-next")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.repo / self.NEXT_NAME).read_bytes(), before)
        self.assertEqual(self.load(self.CANARY_NAME)["canary"]["candidate"], "local-simulator-next")
        self.assertIs(self.hold(), True)

    def test_the_canary_and_the_rollback_work_on_the_result(self):
        self.assertEqual(self.deploy("demo-v2").returncode, 0)
        self.git("push", "-q", "origin", "HEAD:main")
        result = self.run_script("promote.sh", "10")
        self.assertEqual(result.returncode, 0, result.stderr)
        files = rollback.pull_request_files(lambda path: (self.repo / path).read_text(encoding="utf-8"))
        self.assertIn("share: 0", files[rollback.CANARY_FILE])
        self.assertIn("canaryHold: false", files[rollback.STABLE_APP_FILE])

    def assert_refused(self, *args, code=1, message=""):
        before = self.git("rev-parse", "HEAD")
        result = self.deploy(*args)
        self.assertEqual(result.returncode, code, result.stderr)
        self.assertIn(message, result.stderr)
        self.assertEqual(self.git("rev-parse", "HEAD"), before)
        self.assertEqual(self.git("status", "--porcelain").strip(), "")
        self.assertFalse(self.log.exists())

    def test_bad_names_are_refused(self):
        self.assert_refused(code=2, message="usage")
        for name in ("../x", "A", "a b", "-x", "a\nb"):
            with self.subTest(name=name):
                self.assert_refused(name, code=2, message="usage")
        self.assert_refused(STABLE, message="previous release")

    def test_a_candidate_needs_a_catalog_record_of_its_own_name(self):
        self.assert_refused("absent", message="catalog")
        self.commit("serving/catalog/local/demo-v2.yaml", "name: demo-v2", "name: other")
        self.assert_refused("demo-v2", message="catalog")

    def test_one_release_at_a_time(self):
        self.commit(self.STABLE_NAME, "canaryHold: false", "canaryHold: true")
        self.assert_refused("demo-v2", message="already running")
        self.commit(self.STABLE_NAME, "canaryHold: true", "canaryHold: false")
        self.commit(self.CANARY_NAME, "share: 0", "share: 10")
        self.assert_refused("demo-v2", message="already running")


if __name__ == "__main__":
    unittest.main()
