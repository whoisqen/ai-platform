#!/usr/bin/env python3
"""Checks scripts/ci/deploy.sh on a copy of the repository; the cluster tools are stubs."""

import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest

import yaml

REPO = pathlib.Path(__file__).resolve().parents[2]
COPIED = (".github", "apps", "clusters", "observability", "platform", "policies", "scripts", "serving", "talos")
# Logs every call; applications report the commit of their manifest as synced.
KUBECTL = """#!/usr/bin/env bash
echo "kubectl $*" >>"$STUB_LOG"
[[ " $* " != *" -f - "* ]] || { cat; echo ---; } >>"$STUB_LOG.stdin"
if [[ $* == *"get application"* ]]; then printf '%s' "Synced/${STUB_HEALTH:-Healthy}/${STUB_REVISION:-$STUB_SHA}"; fi
"""
RECORD = """#!/usr/bin/env bash
echo "$(basename "$0") $*" >>"$STUB_LOG"
"""
ALL = [
    "prometheus", "keda", "ingress", "agent-router", "example", "local-simulator", "gateway", "kyverno",
    "postgres", "external-secrets", "openbao", "grafana", "loki", "gateway-admission",
]


class DeployTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="deploy-")
        self.addCleanup(temporary.cleanup)
        self.work = pathlib.Path(temporary.name)
        self.repo = self.work / "repo"
        for top in COPIED:
            shutil.copytree(REPO / top, self.repo / top, symlinks=True, ignore=shutil.ignore_patterns("charts", "__pycache__"))
        for name, text in (("git.sh", RECORD), ("up.sh", RECORD)):
            (self.repo / "scripts" / "local" / name).write_text(text, encoding="utf-8")
        self.git("init", "-q", "-b", "main")
        self.base = self.commit()
        self.stubs = self.work / "bin"
        self.stubs.mkdir()
        for name, text in (("kubectl", KUBECTL), ("helm", RECORD)):
            (self.stubs / name).write_text(text, encoding="utf-8")
            (self.stubs / name).chmod(0o755)
        self.log = self.work / "log"

    def git(self, *args):
        identity = ["-c", "user.name=test", "-c", "user.email=test@example.invalid", "-c", "commit.gpgsign=false"]
        result = subprocess.run(["git", "-C", str(self.repo), *identity, *args], check=True, capture_output=True, encoding="utf-8")
        return result.stdout.strip()

    def commit(self, *changed):
        for path in changed:
            with (self.repo / path).open("a", encoding="utf-8") as file:
                file.write("\n# changed\n")
        self.git("add", "-A")
        self.git("commit", "-qm", "change", "--allow-empty")
        return self.git("rev-parse", "HEAD")

    def deploy(self, *args, **extra):
        env = {
            **os.environ, "AIP_REPO": str(self.repo), "AIP_PYTHON": sys.executable,
            "PATH": f"{self.stubs}:{os.environ['PATH']}", "STUB_LOG": str(self.log), **extra,
        }
        script = REPO / "scripts" / "ci" / "deploy.sh"
        self.assertTrue(script.is_file(), "scripts/ci/deploy.sh is missing")
        return subprocess.run(["bash", str(script), *args], env=env, capture_output=True, encoding="utf-8", check=False, timeout=120)

    def plan(self, *changed, base=None, images=None):
        sha = self.commit(*changed)
        out = self.work / f"plan-{sha}"
        args = ["plan", "--sha", sha, "--base", self.base if base is None else base, "--out", str(out)]
        if images:
            args += ["--images", str(images)]
        result = self.deploy(*args)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.git("reset", "-q", "--hard", self.base)
        return sha, out, (out / "selected").read_text(encoding="utf-8").split()

    def test_only_the_changed_component_with_the_checked_commit(self):
        sha, out, selected = self.plan("platform/delivery/example/values.yaml")
        self.assertEqual(selected, ["example"])
        app = yaml.safe_load((out / "apps" / "example.yaml").read_text(encoding="utf-8"))
        self.assertEqual(app["spec"]["source"]["targetRevision"], sha)
        self.assertEqual([p.name for p in (out / "apps").iterdir()], ["example.yaml"])

    def test_dependencies_come_first(self):
        _, _, selected = self.plan("serving/catalog/local/local-simulator.yaml")
        self.assertEqual(selected, ["prometheus", "keda", "local-simulator"])
        _, _, selected = self.plan("apps/gateway/chart/values.yaml")
        self.assertEqual(selected, ["prometheus", "keda", "ingress", "agent-router", "local-simulator", "gateway"])

    def test_files_reached_through_links_count(self):
        _, _, selected = self.plan("observability/dashboards/platform.json")
        self.assertEqual(selected, ["prometheus", "grafana"])

    def test_nothing_to_deploy_for_documents_and_other_profiles(self):
        for path in ("apps/README.md", "clusters/prod/apps/keda.yaml", "apps/gateway/routes.yaml"):
            with self.subTest(path):
                self.assertEqual(self.plan(path)[2], [])

    def test_policies_and_images_need_kyverno(self):
        self.assertEqual(self.plan("policies/images/public-images.yaml")[2], ["kyverno"])
        self.assertEqual(sorted(self.plan("policies/gateway/restrict-lua.yaml")[2]), ["gateway-admission", "kyverno"])
        images = self.work / "images"
        images.mkdir()
        (images / "images.txt").write_text(f"demo 10.5.0.230:5000/demo@sha256:{'a' * 64}\n", encoding="utf-8")
        self.assertEqual(self.plan("apps/README.md", images=images)[2], ["kyverno"])

    def test_without_a_base_or_after_a_delivery_change_everything_is_deployed(self):
        for arguments in ({"base": ""}, {"base": "0" * 40}):
            self.assertEqual(sorted(self.plan(**arguments)[2]), sorted(ALL))
        self.assertEqual(sorted(self.plan("platform/delivery/argocd/values.yaml")[2]), sorted(ALL))

    def test_a_change_of_what_builds_the_ci_cluster_deploys_everything(self):
        for path in (
            "platform/network/cilium/values.yaml", "platform/data/storage/local/Chart.yaml", "talos/ci/cluster.yaml",
            "scripts/local/up.sh", "scripts/local/git.sh", "scripts/local/registry.sh", "scripts/local/keys.sh",
            "scripts/ci/image.sh", ".github/workflows/cluster-ci.yml",
        ):
            with self.subTest(path):
                self.assertEqual(sorted(self.plan(path)[2]), sorted(ALL))

    def test_another_commit_than_the_checkout_is_refused(self):
        other = self.commit("apps/README.md")
        self.git("reset", "-q", "--hard", self.base)
        result = self.deploy("plan", "--sha", other, "--base", self.base, "--out", str(self.work / "no"))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("checkout", result.stderr)

    def apply(self, **extra):
        images = self.work / "images"
        images.mkdir()
        reference = f"10.5.0.230:5000/demo@sha256:{'a' * 64}"
        (images / "images.txt").write_text(f"demo {reference}\n", encoding="utf-8")
        (images / "signer.pub").write_text("-----BEGIN PUBLIC KEY-----\nSAMPLE\n-----END PUBLIC KEY-----\n", encoding="utf-8")
        sha = self.commit("serving/catalog/local/local-simulator.yaml")
        result = self.deploy("apply", "--sha", sha, "--base", self.base, "--images", str(images),
                             STUB_SHA=sha, AIP_WAIT_SECONDS="2", **extra)
        return sha, reference, result

    def test_apply_delivers_the_commit_wave_by_wave_and_probes_the_images(self):
        sha, reference, result = self.apply()
        self.assertEqual(result.returncode, 0, result.stderr)
        log = self.log.read_text(encoding="utf-8")
        self.assertIn(f"git.sh push {sha} checked", log)
        self.assertIn("up.sh secrets", log)
        positions = [log.index(f"apps/{name}.yaml") for name in ("prometheus", "keda", "local-simulator", "kyverno")]
        self.assertEqual(positions, sorted(positions))
        stdin = pathlib.Path(f"{self.log}.stdin").read_text(encoding="utf-8")
        self.assertIn("name: ci-images", stdin)
        self.assertIn("SAMPLE", stdin)
        self.assertNotIn("__SIGNER_PUBLIC_KEY__", stdin)
        self.assertIn(reference, stdin)
        self.assertIn("--dry-run=server", log)

    def test_apply_fails_when_an_application_does_not_become_healthy(self):
        _, _, result = self.apply(STUB_HEALTH="Degraded")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("prometheus", result.stderr)

    def test_apply_does_not_accept_another_synced_revision(self):
        _, _, result = self.apply(STUB_REVISION="0" * 40)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("prometheus is not Synced and Healthy", result.stderr)


class WorkflowTest(unittest.TestCase):
    def test_pull_requests_and_main_get_a_ci_cluster_with_their_own_commit(self):
        path = REPO / ".github" / "workflows" / "cluster-ci.yml"
        self.assertTrue(path.is_file(), ".github/workflows/cluster-ci.yml is missing")
        workflow = yaml.safe_load(path.read_text(encoding="utf-8"))
        # PyYAML reads the key "on" as True; a paths filter would leave a required check pending
        self.assertEqual(workflow[True], {"pull_request": None, "push": {"branches": ["main"]}})
        self.assertEqual(workflow["permissions"], {"contents": "read"})
        (job,) = workflow["jobs"].values()
        self.assertEqual(job["runs-on"], "ubuntu-24.04")
        self.assertLessEqual(job["timeout-minutes"], 20)
        self.assertEqual(job["env"]["PROFILE"], "ci")
        script = "\n".join(step.get("run", "") for step in job["steps"])
        order = ["scripts/ci/deploy.sh plan", "make local", "scripts/ci/image.sh", "scripts/ci/deploy.sh apply"]
        positions = [script.find(command) for command in order]
        self.assertNotIn(-1, positions, order)
        self.assertEqual(positions, sorted(positions))
        self.assertIn('--sha "$(git rev-parse HEAD)"', script)
        # the Git storage of the cluster rejects a push from a shallow clone
        (checkout,) = [step for step in job["steps"] if step.get("uses", "").startswith("actions/checkout@")]
        self.assertEqual(checkout["with"]["fetch-depth"], 0)

    def test_runs_on_main_are_never_cancelled_or_replaced(self):
        workflow = yaml.safe_load((REPO / ".github" / "workflows" / "cluster-ci.yml").read_text(encoding="utf-8"))
        # a group per commit on main: a shared group drops a pending run even without cancel-in-progress
        self.assertEqual(workflow["concurrency"], {
            "group": "cluster-ci-${{ github.event_name == 'pull_request' && github.ref || github.sha }}",
            "cancel-in-progress": "${{ github.event_name == 'pull_request' }}",
        })

    def test_the_base_is_the_first_parent_of_a_pull_request_and_the_previous_head_of_a_push(self):
        workflow = yaml.safe_load((REPO / ".github" / "workflows" / "cluster-ci.yml").read_text(encoding="utf-8"))
        (job,) = workflow["jobs"].values()
        (step,) = [step for step in job["steps"] if step.get("id") == "changed"]
        self.assertEqual(step["env"], {"BEFORE": "${{ github.event.before }}"})
        with tempfile.TemporaryDirectory(prefix="select-") as temporary:
            work = pathlib.Path(temporary)
            (work / "scripts" / "ci").mkdir(parents=True)
            (work / "scripts" / "ci" / "changed-images.py").write_text('print("[]")\n', encoding="utf-8")
            deploy = work / "scripts" / "ci" / "deploy.sh"
            deploy.write_text('#!/usr/bin/env bash\nmkdir -p "${!#}"\n: >"${!#}/selected"\n', encoding="utf-8")
            deploy.chmod(0o755)
            git = ["git", "-C", temporary, "-c", "user.name=test", "-c", "user.email=test@example.invalid", "-c", "commit.gpgsign=false"]
            subprocess.run([*git, "init", "-q"], check=True)
            for _ in range(2):
                subprocess.run([*git, "commit", "-qm", "change", "--allow-empty"], check=True)
            parent = subprocess.run([*git, "rev-parse", "HEAD^1"], check=True, capture_output=True, encoding="utf-8").stdout.strip()
            for event, before, base in (
                ("pull_request", "", parent), ("push", "1" * 40, "1" * 40), ("push", "0" * 40, "0" * 40),
            ):
                with self.subTest(event=event, before=before):
                    output = work / "output"
                    output.write_text("", encoding="utf-8")
                    env = {
                        **os.environ, "GITHUB_EVENT_NAME": event, "BEFORE": before,
                        "GITHUB_OUTPUT": str(output), "RUNNER_TEMP": temporary,
                    }
                    subprocess.run(["bash", "-eo", "pipefail", "-c", step["run"]], cwd=work, env=env, check=True)
                    self.assertIn(f"base={base}\n", output.read_text(encoding="utf-8"))

    def test_the_administrator_login_is_checked_on_the_ci_cluster_without_keycloak(self):
        workflow = yaml.safe_load((REPO / ".github" / "workflows" / "cluster-ci.yml").read_text(encoding="utf-8"))
        (job,) = workflow["jobs"].values()
        scripts = [step.get("run", "") for step in job["steps"]]
        (step,) = [text for text in scripts if "tests/access/admin_access_test.sh" in text]
        self.assertIn("AIP_LIVE=1", step)
        self.assertIn("get namespace keycloak", step)
        # the cluster has to exist and be in its final state
        delivered = next(i for i, text in enumerate(scripts) if "scripts/ci/deploy.sh apply" in text)
        self.assertGreater(scripts.index(step), delivered)


if __name__ == "__main__":
    unittest.main()
