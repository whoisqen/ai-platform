#!/usr/bin/env python3
"""Checks how .github/workflows/models.yml puts the comparison report into the pull request (008 T008)."""

import json
import os
import pathlib
import re
import subprocess
import tempfile
import unittest

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
WORKFLOW = yaml.safe_load((ROOT / ".github" / "workflows" / "models.yml").read_text(encoding="utf-8"))
MARKER = "<!-- model-comparison-report -->"
BOT = "github-actions[bot]"

# Records writes and answers the comment list through the real jq.
GH = """#!/usr/bin/env python3
import json, os, subprocess, sys
args = sys.argv[1:]
if os.environ.get("GH_FAIL"):
    sys.exit(1)
if "--method" in args:
    call = {"method": args[args.index("--method") + 1], "path": args[args.index("--method") + 2], "body": json.load(sys.stdin)["body"]}
    with open(os.environ["GH_LOG"], "a") as log:
        log.write(json.dumps(call) + "\\n")
else:
    query = args[args.index("--jq") + 1]
    sys.exit(subprocess.run(["jq", "-r", query, os.environ["GH_COMMENTS"]]).returncode)
"""


def steps(job, action):
    return [s for s in WORKFLOW["jobs"][job]["steps"] if s.get("uses", "").startswith(f"actions/{action}@")]


def executable(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    path.chmod(0o755)


class Jobs(unittest.TestCase):
    def test_only_the_report_job_can_write_and_only_to_pull_requests(self):
        self.assertEqual(WORKFLOW["permissions"], {"contents": "read"})
        self.assertNotIn("permissions", WORKFLOW["jobs"]["models"])
        self.assertEqual(WORKFLOW["jobs"]["report"]["permissions"], {"pull-requests": "write"})
        self.assertEqual(sorted(WORKFLOW["jobs"]), ["models", "report"])

    def test_report_job_runs_when_blocked_but_not_for_forks(self):
        job = WORKFLOW["jobs"]["report"]
        self.assertEqual(job["needs"], "models")
        self.assertEqual(
            [part.strip() for part in job["if"].split("&&")],
            [
                "!cancelled()",
                "github.event_name == 'pull_request'",
                "github.event.pull_request.head.repo.full_name == github.repository",
            ],
        )

    def test_report_job_runs_no_repository_code(self):
        job = WORKFLOW["jobs"]["report"]
        used = [s["uses"] for s in job["steps"] if "uses" in s]
        self.assertEqual(len(used), 1)
        self.assertRegex(used[0], r"^actions/download-artifact@[0-9a-f]{40}$")
        scripts = [s["run"] for s in job["steps"] if "run" in s]
        self.assertEqual(len(scripts), 1)
        self.assertNotIn("${{", scripts[0])

    def test_report_is_handed_over_as_an_artifact_even_when_blocked(self):
        (upload,) = steps("models", "upload-artifact")
        self.assertRegex(upload["uses"], r"@[0-9a-f]{40}$")
        self.assertIn("!cancelled()", upload["if"])
        (download,) = steps("report", "download-artifact")
        self.assertEqual(download["with"]["name"], upload["with"]["name"])
        self.assertEqual(upload["with"]["path"], "${{ runner.temp }}/model-report.md")
        self.assertEqual(download["with"]["path"], "${{ runner.temp }}/report")


class CompareStep(unittest.TestCase):
    def test_a_blocked_comparison_still_leaves_the_report_and_fails(self):
        (step,) = [s for s in WORKFLOW["jobs"]["models"]["steps"] if "compare.py" in s.get("run", "")]
        with tempfile.TemporaryDirectory() as directory:
            work = pathlib.Path(directory)
            stub = '#!/bin/sh\ncase "$2" in */compare.py) echo blocked; exit 1 ;; esac\n'
            executable(work / ".local" / "venv-quality" / "bin" / "python", stub)
            env = {"PATH": os.environ["PATH"], "BASE_SHA": "", "RUNNER_TEMP": directory,
                   "GITHUB_STEP_SUMMARY": str(work / "summary")}
            done = subprocess.run(["bash", "-e", "-c", step["run"]], cwd=work, env=env, capture_output=True)
            self.assertEqual(done.returncode, 1, done.stderr)
            self.assertEqual((work / "model-report.md").read_text(), "blocked\n")
            self.assertEqual((work / "summary").read_text(), "blocked\n")


class CommentStep(unittest.TestCase):
    def post(self, report, comments=(), **extra):
        (step,) = [s for s in WORKFLOW["jobs"]["report"]["steps"] if "run" in s]
        with tempfile.TemporaryDirectory() as directory:
            work = pathlib.Path(directory)
            executable(work / "bin" / "gh", GH)
            if report is not None:
                (work / "report").mkdir()
                (work / "report" / "model-report.md").write_text(report, encoding="utf-8")
            (work / "comments.json").write_text(json.dumps(list(comments)), encoding="utf-8")
            env = {name: "value" for name in step["env"]}
            env.update(PATH=f"{work / 'bin'}:{os.environ['PATH']}", RUNNER_TEMP=directory, PR="7", HEAD_SHA="abc123",
                       RUN_URL="https://example.test/run", GITHUB_REPOSITORY="owner/repo",
                       GH_LOG=str(work / "log"), GH_COMMENTS=str(work / "comments.json"), **extra)
            done = subprocess.run(["bash", "-e", "-c", step["run"]], cwd=work, env=env, capture_output=True, text=True)
            log = (work / "log").read_text() if (work / "log").exists() else ""
            self.assertFalse((work / "injected").exists())
            return done, [json.loads(line) for line in log.splitlines()]

    def one(self, report, comments=()):
        done, calls = self.post(report, comments)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(len(calls), 1, calls)
        self.assertTrue(calls[0]["body"].startswith(MARKER + "\n"))
        self.assertIn("abc123", calls[0]["body"])
        return calls[0]

    def test_first_report_creates_a_comment(self):
        call = self.one("## Blocked\n")
        self.assertEqual((call["method"], call["path"]), ("POST", "repos/owner/repo/issues/7/comments"))
        self.assertIn("## Blocked", call["body"])

    def test_later_report_updates_the_same_comment(self):
        comments = [
            {"id": 1, "user": {"login": "someone"}, "body": MARKER + "\ncopied"},
            {"id": 2, "user": {"login": BOT}, "body": "another workflow"},
            {"id": 3, "user": {"login": BOT}, "body": MARKER + "\nold"},
            {"id": 4, "user": {"login": BOT}, "body": MARKER + "\nsecond"},
        ]
        call = self.one("new\n", comments)
        self.assertEqual((call["method"], call["path"]), ("PATCH", "repos/owner/repo/issues/comments/3"))

    def test_report_is_data_and_mentions_nobody(self):
        body = self.one("$(touch injected) `touch injected` ${{ github.token }} \"' @someone\n")["body"]
        self.assertIn("$(touch injected) `touch injected` ${{ github.token }} \"' &#64;someone", body)
        self.assertNotIn("@", body)

    def test_too_large_report_is_left_out(self):
        body = self.one("x" * 60001)["body"]
        self.assertLess(len(body), 1000)
        self.assertIn("too large", body)
        self.assertIn("x" * 60000, self.one("x" * 60000)["body"])

    def test_missing_or_empty_report_replaces_the_old_one(self):
        old = [{"id": 3, "user": {"login": BOT}, "body": MARKER + "\npassed"}]
        for report in (None, ""):
            with self.subTest(report=report):
                call = self.one(report, old)
                self.assertEqual(call["method"], "PATCH")
                self.assertIn("No comparison report", call["body"])

    def test_api_failure_fails_the_step(self):
        done, calls = self.post("report\n", GH_FAIL="1")
        self.assertNotEqual(done.returncode, 0)
        self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main()
