#!/usr/bin/env python3
"""Pre-merge check: no approval, a new commit, a fork and no free GPU never start it."""

import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "models"))
import premerge  # noqa: E402

REPO = "example/platform"
SHA, OTHER = "a" * 40, "b" * 40


def pull(head_repo=REPO, sha=SHA):
    return {"number": 5, "head": {"sha": sha, "repo": {"full_name": head_repo}}, "base": {"repo": {"full_name": REPO}}}


def comment(body, login="maintainer"):
    return {"body": body, "user": {"login": login}}


APPROVAL = [comment(f"/evaluate {SHA}")]


class Fake:
    def __init__(self, comments=APPROVAL, files=("serving/catalog/prod/qwen-shared.yaml",), heads=(SHA, SHA)):
        self.comment_list, self.file_list, self.heads, self.statuses = comments, list(files), list(heads), []

    def pull(self, number):
        return pull(sha=self.heads.pop(0) if len(self.heads) > 1 else self.heads[0])

    def comments(self, number):
        return self.comment_list

    def files(self, number):
        return [{"filename": f, "status": "modified"} for f in self.file_list]

    def content(self, path, sha):
        return f"{path}@{sha}".encode()

    def verdict(self, sha):
        return next((d for s, _, d in reversed(self.statuses) if s == sha), None)

    def status(self, sha, state, description):
        self.statuses.append((sha, state, description))


class PremergeTest(unittest.TestCase):
    def check(self, github, free=True, result=(0, "passed")):
        self.runs = []

        def evaluate(data):
            self.runs.append(data)
            if isinstance(result, Exception):
                raise result
            return result

        return premerge.check(github, pull(), ["maintainer"], free, evaluate)

    def assert_not_started(self, github, state, code, **options):
        self.assertEqual(self.check(github, **options), (state, code))
        self.assertEqual(self.runs, [])
        self.assertEqual(github.statuses, [(SHA, state, code)])

    def test_without_approval(self):
        self.assert_not_started(Fake(comments=[]), "pending", "awaiting-approval")

    def test_approval_by_someone_else(self):
        self.assert_not_started(Fake(comments=[comment(f"/evaluate {SHA}", "visitor")]), "pending", "awaiting-approval")

    def test_new_commit_needs_a_new_approval(self):
        self.assert_not_started(Fake(comments=[comment(f"/evaluate {OTHER}")]), "pending", "awaiting-approval")

    def test_approval_is_the_whole_comment(self):
        self.assert_not_started(Fake(comments=[comment(f"do not /evaluate {SHA}")]), "pending", "awaiting-approval")

    def test_fork_is_refused(self):
        github = Fake()
        self.assertEqual(premerge.check(github, pull(head_repo="other/platform"), ["maintainer"], True, self.fail), ("failure", "fork-rejected"))

    def test_no_free_gpu_stays_pending(self):
        self.assert_not_started(Fake(), "pending", "no-gpu", free=False)

    def test_approved_commit_runs_on_data_files_only(self):
        github = Fake(files=("serving/catalog/prod/qwen-shared.yaml", "scripts/models/compare.py", "assistants/support/instructions.md",
                             "serving/catalog/prod/../../chart/values.yaml"))
        self.assertEqual(self.check(github), ("success", "passed"))
        self.assertEqual(sorted(self.runs[0]), ["assistants/support/instructions.md", "serving/catalog/prod/qwen-shared.yaml"])
        self.assertEqual(github.statuses[-1], (SHA, "success", "passed"))

    def test_a_decided_commit_is_not_tested_again(self):
        for result, decided in (((0, ""), ("success", "passed")), ((1, ""), ("failure", "blocked"))):
            github = Fake()
            self.check(github, result=result)
            self.assertEqual(self.check(github, result=result), decided)
            self.assertEqual(self.runs, [])
            self.assertEqual(len(github.statuses), 1)

    def test_blocked_candidate(self):
        self.assertEqual(self.check(Fake(), result=(1, "blocked")), ("failure", "blocked"))

    def test_failed_run_reports_only_a_code(self):
        github = Fake()
        self.assertEqual(self.check(github, result=RuntimeError("secret answer text")), ("error", "run-failed"))
        self.assertNotIn("secret", str(github.statuses))

    def test_commit_pushed_during_the_run_gets_no_verdict(self):
        github = Fake(heads=(SHA, OTHER))
        self.assertEqual(self.check(github), ("pending", "head-changed"))
        self.assertNotIn("success", [state for _, state, _ in github.statuses])

    def test_nothing_to_evaluate(self):
        self.assert_not_started(Fake(files=("docs/model-release.md",)), "success", "no-release-data")


class FreeGpuTest(unittest.TestCase):
    def test_requests_of_running_pods_are_subtracted(self):
        nodes = [{"status": {"allocatable": {"nvidia.com/gpu": "8"}}}, {"status": {"allocatable": {"cpu": "4"}}}]

        def pod(gpus, phase="Running"):
            return {"status": {"phase": phase}, "spec": {"containers": [{"resources": {"limits": {"nvidia.com/gpu": str(gpus)}}}, {}]}}

        self.assertEqual(premerge.free_gpus(nodes, [pod(2), pod(1, "Pending"), pod(4, "Succeeded")]), 5)
        self.assertEqual(premerge.free_gpus([], []), 0)


class ManifestTest(unittest.TestCase):
    def test_the_workflow_runs_from_main_without_incoming_connections(self):
        text = (ROOT / "platform" / "automation" / "model-tests" / "premerge.yaml").read_text(encoding="utf-8")
        self.assertIn("scripts/models/premerge.py", text)
        self.assertIn("preemptionPolicy: Never", text)
        self.assertIn("tar.gz/refs/heads/main", text)
        self.assertNotIn("kind: Service\n", text)


if __name__ == "__main__":
    unittest.main()
