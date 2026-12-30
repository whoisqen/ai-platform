#!/usr/bin/env python3
"""Runs the history scan of checks.yml on throwaway repositories: a committed token must block the merge."""

import pathlib
import secrets
import string
import subprocess
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github" / "workflows" / "checks.yml"


def scan_command():
    """The single-line run of the step, read without a YAML library."""
    lines = WORKFLOW.read_text(encoding="utf-8").splitlines()
    start = next(i for i, line in enumerate(lines) if line.strip() == "- name: Scan history for secrets")
    run = lines[start + 1].strip()
    assert run.startswith("run: "), "the scan step must be a single-line run"
    return run.removeprefix("run: ")


def fake_token():
    # Built at run time so that no token-like string is stored in this repository.
    return "ghp_" + "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(36))


class SecretScan(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.repo = pathlib.Path(self.directory.name)
        self.git("init", "-q", "-b", "main")
        self.commit("README.md", "clean\n")

    def git(self, *args):
        identity = ["-c", "user.name=test", "-c", "user.email=test@example.test", "-c", "commit.gpgsign=false"]
        subprocess.run(["git", *identity, *args], cwd=self.repo, check=True, capture_output=True)

    def commit(self, name, text):
        (self.repo / name).write_text(text, encoding="utf-8")
        self.git("add", name)
        self.git("commit", "-q", "-m", name)

    def blocked(self):
        result = subprocess.run(["bash", "-c", scan_command()], cwd=self.repo, capture_output=True, text=True)
        self.assertIn(result.returncode, (0, 1), result.stderr)
        return result.returncode == 1

    def test_clean_history_passes(self):
        self.assertFalse(self.blocked())

    def test_token_removed_by_a_later_commit_blocks(self):
        self.commit("config", f"token = {fake_token()}\n")
        self.commit("config", "token =\n")
        self.assertTrue(self.blocked())

    def test_allow_comment_does_not_hide_a_token(self):
        self.commit("config", f"token = {fake_token()} # gitleaks:allow\n")
        self.assertTrue(self.blocked())

    def test_token_added_while_merging_blocks(self):
        self.git("checkout", "-q", "-b", "side")
        self.commit("side", "side\n")
        self.git("checkout", "-q", "main")
        self.commit("main", "main\n")
        self.git("merge", "-q", "--no-ff", "--no-commit", "side")
        (self.repo / "merged").write_text(f"token = {fake_token()}\n", encoding="utf-8")
        self.git("add", "merged")
        self.git("commit", "-q", "-m", "merge")
        self.git("rm", "-q", "merged")
        self.git("commit", "-q", "-m", "remove")
        self.assertTrue(self.blocked())

    def test_repository_has_no_scanner_exceptions(self):
        for name in (".gitleaks.toml", ".gitleaksignore"):
            self.assertFalse((ROOT / name).exists(), name)


if __name__ == "__main__":
    unittest.main()
