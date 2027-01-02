#!/usr/bin/env python3
"""Checks scripts/ci/prod-bootstrap.sh and its runbook on a copy of the repository; kubectl, helm and curl are stubs."""

import hashlib
import os
import pathlib
import re
import shutil
import subprocess
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "ci" / "prod-bootstrap.sh"
RUNBOOK = ROOT / "docs" / "runbooks" / "prod-bootstrap.md"
CRD = "kind: CustomResourceDefinition\n"

KUBECTL = """#!/usr/bin/env bash
echo "kubectl $*" >>"$LOG"
[[ -z $FAIL_ON || "kubectl $*" != *"$FAIL_ON"* ]] || exit 1
[[ -z $MISSING || " $* " != *" get secret $MISSING "* ]] || exit 1
[[ $* != "config current-context" ]] || echo admin@prod
[[ " $* " != *" -f - "* ]] || cat >/dev/null
"""
HELM = """#!/usr/bin/env bash
echo "helm $*" >>"$LOG"
[[ -z $FAIL_ON || "helm $*" != *"$FAIL_ON"* ]] || exit 1
"""
CURL = """#!/usr/bin/env bash
echo "curl $*" >>"$LOG"
while (($#)); do [[ $1 != -o ]] || printf '%s' "$CRD_BODY" >"$2"; shift; done
"""
# The steps that change the cluster, in the order of the runbook.
STEPS = [
    r"kubectl apply --server-side",
    r"helm upgrade --install cilium",
    r"kubectl wait --for=condition=Ready nodes",
    r"namespace keycloak",
    r"helm upgrade --install argocd",
    r"kubectl apply -f \S*clusters/prod/root.yaml",
]
WRITES = re.compile(r"^(helm upgrade|kubectl (apply|create|label|annotate|patch|delete))")


class BootstrapTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="bootstrap-")
        self.addCleanup(temporary.cleanup)
        self.work = pathlib.Path(temporary.name)
        self.repo = self.work / "repo"
        for chart in ("platform/network/cilium", "platform/delivery/argocd"):
            shutil.copytree(ROOT / chart, self.repo / chart, ignore=shutil.ignore_patterns("charts"))
        self.write("platform/network/cilium/values-prod.yaml", "cilium: {}\n")
        self.write("clusters/prod/root.yaml", "kind: Application\n")
        self.write("clusters/prod/apps/keycloak.yaml", "repoURL: https://github.com/whoisqen/ai-platform.git\n")
        digest = hashlib.sha256(CRD.encode()).hexdigest()
        self.write("platform/network/cilium/files/gateway-api.sha256", f"{digest}  https://example.test/crd.yaml\n")
        (self.repo / "scripts" / "ci").mkdir(parents=True)
        if SCRIPT.is_file():
            shutil.copy(SCRIPT, self.repo / "scripts" / "ci")
        for name, text in (("kubectl", KUBECTL), ("helm", HELM), ("curl", CURL)):
            self.write(f"../bin/{name}", text)
            (self.work / "bin" / name).chmod(0o755)
        self.write("../kubeconfig", "x\n")
        self.log = self.work / "log"

    def write(self, path, text):
        target = self.repo / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")

    def run_script(self, action="apply", *args, confirm="admin@prod", **extra):
        self.assertTrue(SCRIPT.is_file(), "scripts/ci/prod-bootstrap.sh is missing")
        self.log.write_text("", encoding="utf-8")
        command = ["bash", str(self.repo / "scripts" / "ci" / "prod-bootstrap.sh"), action,
                   "--kubeconfig", str(self.work / "kubeconfig")]
        if action == "apply" and confirm:
            command += ["--confirm", confirm]
        env = {**os.environ, "PATH": f"{self.work / 'bin'}:{os.environ['PATH']}", "LOG": str(self.log),
               "CRD_BODY": CRD, "FAIL_ON": "", "MISSING": "", **extra}
        return subprocess.run([*command, *args], env=env, capture_output=True, text=True, check=False, timeout=60)

    def lines(self):
        return self.log.read_text(encoding="utf-8").splitlines()

    def writes(self):
        return [line for line in self.lines() if WRITES.match(line)]

    def positions(self, lines, steps=STEPS):
        found = []
        for step in steps:
            matches = [i for i, line in enumerate(lines) if re.search(step, line)]
            self.assertTrue(matches, f"no step {step} in {lines}")
            found.append(matches[0])
        return found

    def test_apply_runs_the_steps_in_order_and_can_be_repeated(self):
        for _ in range(2):
            result = self.run_script()
            self.assertEqual(result.returncode, 0, result.stderr)
            positions = self.positions(self.lines())
            self.assertEqual(positions, sorted(positions))
        # a second run must not fail on what exists already
        self.assertFalse([line for line in self.writes() if line.startswith("kubectl create") and "--dry-run" not in line])
        (cilium,) = [line for line in self.writes() if "upgrade --install cilium" in line]
        self.assertRegex(cilium, r"--namespace kube-system .*-f \S*/cilium/values\.yaml -f \S*/cilium/values-prod\.yaml")
        (argocd,) = [line for line in self.writes() if "upgrade --install argocd" in line]
        self.assertRegex(argocd, r"--namespace argocd .*-f \S*/argocd/values\.yaml -f \S*/argocd/values-prod\.yaml")

    def test_check_changes_nothing(self):
        result = self.run_script("check")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.writes(), [])

    def test_apply_needs_the_name_of_the_context(self):
        for confirm in ("", "admin@other"):
            with self.subTest(confirm):
                result = self.run_script(confirm=confirm)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(self.writes(), [])

    def test_a_missing_precondition_is_named_and_nothing_changes(self):
        cases = [
            ({"MISSING": "openbao-unseal"}, None, "openbao-unseal"),
            ({"MISSING": "acme-dns-token"}, None, "acme-dns-token"),
            ({}, "platform/network/cilium/values-prod.yaml", "cilium/values-prod.yaml"),
        ]
        for extra, removed, named in cases:
            with self.subTest(named):
                if removed:
                    (self.repo / removed).unlink()
                result = self.run_script(**extra)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(named, result.stderr)
                self.assertEqual(self.writes(), [])

    def test_the_first_failure_stops_the_run(self):
        result = self.run_script(FAIL_ON="upgrade --install cilium")
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("argocd", " ".join(self.writes()))

    def test_a_crd_file_with_another_checksum_is_not_applied(self):
        result = self.run_script(CRD_BODY="changed")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.writes(), [])

    def test_private_values_are_required_once_the_repository_uses_them(self):
        self.write("clusters/prod/private-example/argocd.yaml", "a: b\n")
        self.write("clusters/prod/apps/keycloak.yaml", "repoURL: https://git.example.invalid/ai-platform-config.git\n")
        result = self.run_script()
        self.assertIn("git.example.invalid", result.stderr)
        self.write("clusters/prod/apps/keycloak.yaml", "repoURL: https://example.test/config.git\n")
        result = self.run_script()
        self.assertIn("--private-values", result.stderr)
        self.write("../private/clusters/prod/argocd.yaml", "a: b\n")
        private = str(self.work / "private")
        result = self.run_script("apply", "--private-values", private, MISSING="ai-platform-config")
        self.assertIn("ai-platform-config", result.stderr)
        self.assertEqual(self.writes(), [])
        result = self.run_script("apply", "--private-values", private)
        self.assertEqual(result.returncode, 0, result.stderr)
        (argocd,) = [line for line in self.writes() if "upgrade --install argocd" in line]
        self.assertIn(f"-f {private}/clusters/prod/argocd.yaml", argocd)


class RunbookTest(unittest.TestCase):
    def test_the_runbook_has_the_same_steps_in_the_same_order(self):
        if not RUNBOOK.is_file():
            self.skipTest("NOT CHECKED: docs/runbooks/prod-bootstrap.md is not in this tree yet (branch gap-p4-exposure)")
        blocks = re.findall(r"```bash\n(.*?)```", RUNBOOK.read_text(encoding="utf-8"), re.DOTALL)
        text = "".join(blocks).replace("\\\n", " ")
        lines = text.splitlines()
        steps = [step.replace(r"namespace keycloak", r"for namespace in keycloak") for step in STEPS]
        found = [next((i for i, line in enumerate(lines) if re.search(step, line)), None) for step in steps]
        self.assertNotIn(None, found, list(zip(steps, found)))
        self.assertEqual(found, sorted(found))
        script = SCRIPT.read_text(encoding="utf-8")
        for name in re.findall(r"create secret generic (\S+)", text):
            self.assertIn(name, script, f"the script does not check Secret {name} of the runbook")
        for namespace in re.search(r"for namespace in (.+); do", text).group(1).split():
            self.assertIn(namespace, script)


if __name__ == "__main__":
    unittest.main()
