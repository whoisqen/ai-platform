#!/usr/bin/env python3
"""Runs the history scan of checks.yml on throwaway repositories: a committed token must block the merge; so must the commit hook."""

import os
import pathlib
import secrets
import shlex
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


def hook_command():
    """The entry of the gitleaks hook of pre-commit, a single-quoted YAML scalar or a plain one."""
    text = (ROOT / ".pre-commit-config.yaml").read_text(encoding="utf-8")
    entry = text.split("- id: gitleaks\n", 1)[1].split("entry: ", 1)[1].split("\n", 1)[0]
    return shlex.split(entry)


class CommitHook(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.tree = pathlib.Path(self.directory.name)

    def write(self, name, text):
        path = self.tree / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return name

    def scan(self, names, path=None):
        env = dict(os.environ, PATH=path) if path else None
        return subprocess.run([*hook_command(), *names], cwd=self.tree, env=env, capture_output=True, text=True)

    def test_clean_files_pass(self):
        self.assertEqual(self.scan([self.write("a/b/clean", "clean\n"), self.write("c", "clean\n")]).returncode, 0)

    def test_token_in_a_nested_file_blocks_and_is_named(self):
        names = [self.write("c", "clean\n"), self.write("a/b/config", f"token = {fake_token()}\n")]
        result = self.scan(names)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("a/b/config", result.stdout + result.stderr)

    def test_only_the_passed_files_are_scanned(self):
        self.write("other", f"token = {fake_token()}\n")
        self.assertEqual(self.scan([self.write("c", "clean\n")]).returncode, 0)

    def test_one_scanner_process_serves_all_files(self):
        calls = self.tree / "calls"
        stub = self.tree / "bin" / "gitleaks"
        self.write("bin/gitleaks", f'#!/bin/sh\necho call >>"{calls}"\n')
        stub.chmod(0o755)
        names = [self.write(f"f{n}", "clean\n") for n in range(3)]
        self.assertEqual(self.scan(names, f"{stub.parent}:{os.environ['PATH']}").returncode, 0)
        self.assertEqual(calls.read_text(encoding="utf-8").splitlines(), ["call"])


if __name__ == "__main__":
    unittest.main()
