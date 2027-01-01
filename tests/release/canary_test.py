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

STABLE, NEW = "local-simulator", "local-simulator-next"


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


class PromoteTest(unittest.TestCase):
    """promote.sh runs in a copy of the repository files with a local remote and a fake gh."""

    FILES = ("scripts/models/promote.sh", "apps/gateway/canary.yaml", "clusters/local/apps/local-simulator.yaml")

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

    def git(self, *args, cwd=None):
        return subprocess.run(["git", *args], cwd=cwd or self.repo, env=self.env, check=True, capture_output=True, encoding="utf-8").stdout

    def promote(self, step):
        return subprocess.run(["bash", "scripts/models/promote.sh", step], cwd=self.repo, env=self.env, capture_output=True, encoding="utf-8")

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


if __name__ == "__main__":
    unittest.main()
