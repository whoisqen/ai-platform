#!/usr/bin/env python3
"""Checks that a pull request from a fork cannot reach secrets, write tokens or own runners."""

import pathlib
import re
import unittest

import yaml

TESTS = pathlib.Path(__file__).resolve().parent
WORKFLOWS = TESTS.parents[1] / ".github" / "workflows"
SAMPLES = TESTS / "fixtures" / "workflows"


def triggers(workflow):
    # PyYAML reads the key "on" as the boolean True.
    on = workflow.get(True, workflow.get("on", {}))
    return {on} if isinstance(on, str) else set(on)


def skips_pull_requests(condition):
    condition = str(condition).removeprefix("${{").removesuffix("}}")
    if "||" in condition:
        return False
    return any(part.strip() == "github.event_name != 'pull_request'" for part in condition.split("&&"))


def skips_forks(condition):
    condition = str(condition).removeprefix("${{").removesuffix("}}")
    if "||" in condition:
        return False
    same_repository = "github.event.pull_request.head.repo.full_name == github.repository"
    return any(part.strip() == same_repository for part in condition.split("&&"))


def github_hosted(job):
    runner = job.get("runs-on")
    if runner == "${{ matrix.runner }}":
        runners = [entry.get("runner") for entry in job.get("strategy", {}).get("matrix", {}).get("include", [])]
    else:
        runners = [runner]
    return bool(runners) and all(isinstance(r, str) and r.startswith("ubuntu-") for r in runners)


def expressions(node, key=None):
    if isinstance(node, dict):
        for child_key, child in node.items():
            yield from expressions(child, child_key)
    elif isinstance(node, list):
        for child in node:
            yield from expressions(child, key)
    elif isinstance(node, str):
        yield from [node] if key == "if" else re.findall(r"\$\{\{(.*?)\}\}", node, re.DOTALL)


def secret_names(node):
    names = set()
    for expression in expressions(node):
        for dotted, quoted in re.findall(r"\bsecrets\b(?:\.([\w-]+)|\[\s*'([^']+)'\s*\])?", expression):
            names.add(dotted or quoted or "(all)")
    return sorted(names - {"GITHUB_TOKEN"})


def permission_problems(permissions):
    if permissions is None:
        return ["no permissions block, the token may be writable"]
    if isinstance(permissions, str):
        return [] if permissions == "read-all" else [f"permissions: {permissions}"]
    return [f"{scope}: {level}" for scope, level in permissions.items() if level == "write"]


def problems(directory):
    workflows = {
        path.name: yaml.safe_load(path.read_text(encoding="utf-8"))
        for path in sorted(directory.glob("*.y*ml"))
    }
    found = []
    queue = []
    for name, workflow in workflows.items():
        for event in ("pull_request_target", "workflow_run"):
            if event in triggers(workflow):
                found.append(f"{name}: trigger {event} runs fork code with repository rights")
        if "pull_request" in triggers(workflow):
            queue.append((name, None))
    seen = set()
    while queue:
        name, inherited = queue.pop()
        if (name, str(inherited)) in seen:
            continue
        seen.add((name, str(inherited)))
        workflow = workflows[name]
        outer = {key: value for key, value in workflow.items() if key not in ("jobs", "on", True)}
        found += [f"{name}: secret {secret} at workflow level" for secret in secret_names(outer)]
        for job_id, job in workflow["jobs"].items():
            if skips_pull_requests(job.get("if", "")):
                continue
            where = f"{name}: job {job_id}:"
            permissions = job.get("permissions", workflow.get("permissions", inherited))
            denied = permission_problems(permissions)
            # A job that forks skip may comment on the pull request of the repository's own branch.
            if skips_forks(job.get("if", "")):
                denied = [problem for problem in denied if problem != "pull-requests: write"]
            found += [f"{where} {problem}" for problem in denied]
            found += [f"{where} secret {secret}" for secret in secret_names(job)]
            if job.get("secrets") == "inherit":
                found.append(f"{where} secrets: inherit")
            called = job.get("uses", "")
            if called.startswith("./"):
                queue.append((pathlib.PurePosixPath(called).name, permissions))
            elif called:
                found.append(f"{where} external reusable workflow {called}")
            elif not github_hosted(job):
                found.append(f"{where} runner is not GitHub-hosted: {job.get('runs-on')}")
    return sorted(set(found))


BAD = {
    "pull-request-target.yml": "pull_request_target",
    "workflow-run.yml": "workflow_run",
    "secret-in-step.yml": "CLOUD_KEY",
    "secret-in-env.yml": "CLOUD_KEY",
    "write-permission.yml": "contents: write",
    "no-permissions.yml": "no permissions",
    "self-hosted.yml": "runner",
    "condition-with-or.yml": "packages: write",
    "secrets-inherit.yml": "inherit",
    "calls-write.yml": "id-token: write",
    "fork-gated-with-or.yml": "pull-requests: write",
    "fork-gated-contents.yml": "contents: write",
}
GOOD = ("gated.yml", "token-only.yml", "fork-gated-comment.yml")


class SampleTest(unittest.TestCase):
    def test_every_bad_sample_is_reported_with_file_and_rule(self):
        found = problems(SAMPLES)
        for name, rule in BAD.items():
            with self.subTest(name):
                self.assertTrue(any(p.startswith(f"{name}:") and rule in p for p in found), found)

    def test_a_fork_gate_allows_nothing_but_pull_request_comments(self):
        found = [p for p in problems(SAMPLES) if p.startswith("fork-gated-contents.yml:")]
        self.assertTrue(any("CLOUD_KEY" in p for p in found), found)
        self.assertFalse(any("pull-requests" in p for p in found), found)

    def test_allowed_samples_are_not_reported(self):
        found = problems(SAMPLES)
        self.assertEqual([p for p in found if p.startswith(GOOD)], [])


class RepositoryTest(unittest.TestCase):
    def test_workflows_give_a_fork_nothing(self):
        self.assertTrue(list(WORKFLOWS.glob("*.yml")))
        self.assertEqual(problems(WORKFLOWS), [])


if __name__ == "__main__":
    unittest.main()
