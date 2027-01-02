#!/usr/bin/env python3
"""Checks scripts/ci/promote-images.py on a temporary repository; crane and gh are stubs, origin is a local directory."""

import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "ci" / "promote-images.py"
OWN = "ghcr.io/whoisqen/ai-platform"
OLD, NEW = "sha256:" + "0" * 64, "sha256:" + "1" * 64
INDEXER = "apps/indexer/chart/values-prod.yaml"
AUTOSCALER = "platform/gpu/cluster-autoscaler/values.yaml"

CRANE = """#!/bin/sh
echo "crane $*" >>"$LOG"
[ -z "$CRANE_FAIL" ] || exit 1
echo "$DIGEST"
"""
GH = """#!/bin/sh
echo "gh $*" >>"$LOG"
case "$2" in
  list) if [ -f "$PRS" ]; then cat "$PRS"; fi ;;
  create) [ -z "$GH_FAIL" ] || exit 1; echo 7 >"$PRS" ;;
esac
"""


class PromoteTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="promote-")
        self.addCleanup(temporary.cleanup)
        self.work = pathlib.Path(temporary.name)
        self.repo, self.origin = self.work / "repo", self.work / "origin.git"
        self.log = self.work / "log"
        for name, text in (("crane", CRANE), ("gh", GH)):
            path = self.work / "bin" / name
            path.parent.mkdir(exist_ok=True)
            path.write_text(text, encoding="utf-8")
            path.chmod(0o755)
        self.env = {
            **os.environ, "PATH": f"{self.work / 'bin'}:{os.environ['PATH']}", "LOG": str(self.log), "DIGEST": NEW,
            "PRS": str(self.work / "prs"), "CRANE_FAIL": "", "GH_FAIL": "",
            "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@localhost",
            "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@localhost", "GIT_CONFIG_GLOBAL": os.devnull,
        }
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(self.origin)], check=True, env=self.env)
        subprocess.run(["git", "clone", "-q", str(self.origin), str(self.repo)], check=True, env=self.env,
                       capture_output=True)
        (self.repo / "scripts" / "ci").mkdir(parents=True)
        if SCRIPT.is_file():
            shutil.copy(SCRIPT, self.repo / "scripts" / "ci")

    def write(self, path, text):
        target = self.repo / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")

    def git(self, *args, repo=None):
        return subprocess.run(["git", "-C", str(repo or self.repo), *args], check=True, env=self.env,
                              capture_output=True, text=True).stdout.strip()

    def publish(self, **files):
        self.write(INDEXER, f"images:\n  indexer: {OWN}/indexer@{OLD}\n  db: ghcr.io/other/db:1@{OLD}\n")
        self.write(AUTOSCALER, f"adapter:\n  image: {OWN}/nebius-autoscaler@{OLD} # pinned\n")
        self.write("policies/images/tests/resources.yaml", f"image: {OWN}/indexer@{OLD}\n")
        for path, text in files.items():
            self.write(path, text)
        self.git("checkout", "-qB", "main")
        self.git("add", "-A")
        self.git("commit", "-qm", "base")
        self.git("push", "-q", "origin", "main")

    def run_script(self, *args, **extra):
        self.assertTrue(SCRIPT.is_file(), "scripts/ci/promote-images.py is missing")
        return subprocess.run([sys.executable, "-B", str(self.repo / "scripts" / "ci" / "promote-images.py"), *args],
                              env={**self.env, **extra}, capture_output=True, text=True, check=False, timeout=60)

    def branches(self):
        return [b for b in self.git("for-each-ref", "--format=%(refname:short)", "refs/heads", repo=self.origin).split()
                if b != "main"]

    def calls(self, prefix):
        lines = self.log.read_text(encoding="utf-8").splitlines() if self.log.exists() else []
        return [line for line in lines if line.startswith(prefix)]

    def test_new_digests_reach_a_pull_request_and_nothing_else_changes(self):
        self.publish()
        head = self.git("rev-parse", "HEAD")
        result = self.run_script()
        self.assertEqual(result.returncode, 0, result.stderr)
        (branch,) = self.branches()
        self.assertTrue(branch.startswith("release/images-"), branch)
        self.assertEqual(self.git("diff", "--name-only", "main", branch, repo=self.origin).split(), [INDEXER, AUTOSCALER])
        self.assertEqual(self.git("show", f"{branch}:{INDEXER}", repo=self.origin),
                         f"images:\n  indexer: {OWN}/indexer@{NEW}\n  db: ghcr.io/other/db:1@{OLD}")
        self.assertIn(f"{OWN}/nebius-autoscaler@{NEW} # pinned", self.git("show", f"{branch}:{AUTOSCALER}", repo=self.origin))
        self.assertEqual(sorted(self.calls("crane")), [f"crane digest {OWN}/indexer:main",
                                                      f"crane digest {OWN}/nebius-autoscaler:main"])
        (create,) = self.calls("gh pr create")
        self.assertIn(f"--base main --head {branch}", create)
        # the checkout of the person who runs it is not touched
        self.assertEqual((self.git("rev-parse", "HEAD"), self.git("status", "--porcelain", "-uno")), (head, ""))
        self.assertEqual(len(self.git("worktree", "list").splitlines()), 1)

    def test_a_rerun_opens_no_second_pull_request(self):
        self.publish()
        self.assertEqual(self.run_script().returncode, 0)
        result = self.run_script()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("already", result.stdout)
        self.assertEqual(len(self.calls("gh pr create")), 1)

    def test_a_rerun_after_a_failed_pull_request_creates_it(self):
        self.publish()
        self.assertNotEqual(self.run_script(GH_FAIL="1").returncode, 0)
        result = self.run_script()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(self.calls("gh pr create")), 2)
        self.assertEqual(len(self.branches()), 1)

    def test_current_digests_change_nothing(self):
        self.publish()
        result = self.run_script(DIGEST=OLD)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("up to date", result.stdout)
        self.assertEqual((self.branches(), self.calls("gh")), ([], []))

    def test_a_repository_without_pinned_own_images_says_so(self):
        self.write("README.md", "x\n")
        self.git("checkout", "-qB", "main")
        self.git("add", "-A")
        self.git("commit", "-qm", "base")
        self.git("push", "-q", "origin", "main")
        result = self.run_script()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("no pinned own images", result.stdout)
        self.assertEqual((self.branches(), self.calls("crane")), ([], []))

    def test_dry_run_only_prints(self):
        self.publish()
        result = self.run_script("--dry-run")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"indexer {NEW}", result.stdout)
        self.assertEqual((self.branches(), self.calls("gh")), ([], []))

    def test_a_registry_error_or_a_bad_digest_changes_nothing(self):
        self.publish()
        for extra in ({"CRANE_FAIL": "1"}, {"DIGEST": "latest"}):
            with self.subTest(extra):
                result = self.run_script(**extra)
                self.assertEqual(result.returncode, 1)
                self.assertIn(f"{OWN}/indexer:main", result.stderr)
                self.assertEqual((self.branches(), self.calls("gh")), ([], []))


if __name__ == "__main__":
    unittest.main()
