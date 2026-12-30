#!/usr/bin/env python3
"""Runs the live part of rollback_test.sh against a stub cluster, so its timing and clean-up are checked offline."""

import os
import pathlib
import shutil
import subprocess
import tempfile
import unittest

REPO = pathlib.Path(__file__).resolve().parents[2]
# Records which image the pushed commit asks for.
GIT_SH = """#!/usr/bin/env bash
set -euo pipefail
[[ $1 == push ]]
git -C "${AIP_GIT_SOURCE}" rev-parse "$2" >"$STUB/head"
git -C "${AIP_GIT_SOURCE}" show "$2:platform/delivery/example/values.yaml" >"$STUB/values"
git -C "${AIP_GIT_SOURCE}" rev-parse "$2^{tree}" >>"$STUB/trees"
"""
# The application is Healthy unless the pushed commit has the broken image.
KUBECTL = """#!/usr/bin/env bash
case "$*" in
  "config current-context") echo admin@ai-platform-local ;;
  *"get application example"*)
    health=Healthy
    if grep -q 'sha256:0\\{64\\}' "$STUB/values"; then health=Progressing; fi
    if [[ -n ${STUB_STUCK:-} && $(wc -l <"$STUB/trees") -ge 3 ]]; then health=Degraded; fi
    printf 'Synced/%s/%s' "$health" "$(cat "$STUB/head")" ;;
esac
"""


class RollbackStubTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="rollback-")
        self.addCleanup(temporary.cleanup)
        work = pathlib.Path(temporary.name)
        self.repo, self.stub = work / "repo", work / "stub"
        for path in ("platform/delivery/example", "tests/gitops", "clusters/local", "scripts"):
            shutil.copytree(REPO / path, self.repo / path)
        (self.repo / "scripts" / "local" / "git.sh").write_text(GIT_SH, encoding="utf-8")
        self.stub.mkdir()
        (self.stub / "trees").write_text("", encoding="utf-8")
        (self.stub / "kubectl").write_text(KUBECTL, encoding="utf-8")
        (self.stub / "kubectl").chmod(0o755)
        self.git("init", "-q", "-b", "main")
        self.git("add", "-A")
        self.git("commit", "-qm", "start")

    def git(self, *args):
        identity = ["-c", "user.name=test", "-c", "user.email=test@example.invalid", "-c", "commit.gpgsign=false"]
        result = subprocess.run(["git", "-C", str(self.repo), *identity, *args], check=True, capture_output=True, encoding="utf-8")
        return result.stdout.strip()

    def rollback(self, **extra):
        script = self.repo / "tests" / "gitops" / "rollback_test.sh"
        self.assertTrue(script.is_file(), "tests/gitops/rollback_test.sh is missing")
        env = {
            **os.environ, "PATH": f"{self.stub}:{os.environ['PATH']}", "STUB": str(self.stub),
            "AIP_LIVE": "1", "KUBECONFIG": "/dev/null", "AIP_LIMIT_SECONDS": "3", **extra,
        }
        return subprocess.run(["bash", str(script)], env=env, capture_output=True, encoding="utf-8", check=False, timeout=60)

    def test_reports_the_time_and_leaves_the_original_commit(self):
        result = self.rollback()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertRegex(result.stdout, r"rollback took \d+ seconds")
        start, broken, reverted, *_ = (self.stub / "trees").read_text(encoding="utf-8").split()
        self.assertNotEqual(broken, start)
        self.assertEqual(reverted, start)
        self.assertEqual((self.stub / "head").read_text(encoding="utf-8").strip(), self.git("rev-parse", "HEAD"))
        self.assertEqual(self.git("status", "--porcelain"), "")

    def test_fails_when_the_previous_version_does_not_return_in_time(self):
        result = self.rollback(STUB_STUCK="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("rollback", result.stderr)
        self.assertEqual((self.stub / "head").read_text(encoding="utf-8").strip(), self.git("rev-parse", "HEAD"))


if __name__ == "__main__":
    unittest.main()
