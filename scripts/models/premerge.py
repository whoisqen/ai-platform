#!/usr/bin/env python3
"""Pre-merge check of a release candidate: runs only for an approved commit and reports a state and a reason code."""

import argparse
import base64
import json
import os
import pathlib
import re
import subprocess
import sys
import tempfile
import urllib.request

import rollback

# The only pull request files that are read; they are data, no code from the pull request runs.
DATA_FILES = re.compile(r"(serving/catalog/prod/[a-z0-9-]+\.yaml|assistants/[a-z0-9-]+/(instructions\.md|assistant\.json))")
CONTEXT = "model-release/premerge"


def approved(comments, sha, maintainers):
    """An approval is a whole, never edited comment by a maintainer that names the exact commit."""
    # Others with write access can edit a comment and it keeps the author's name.
    return any(c["user"]["login"] in maintainers and c["body"].strip() == f"/evaluate {sha}" and c.get("created_at") == c.get("updated_at")
               for c in comments)


def free_gpus(nodes, pods):
    """Allocatable GPUs that no unfinished pod has asked for."""
    total = sum(int(n["status"]["allocatable"].get("nvidia.com/gpu", 0)) for n in nodes)
    used = sum(
        int(c.get("resources", {}).get("limits", {}).get("nvidia.com/gpu", 0))
        for p in pods if p["status"]["phase"] not in ("Succeeded", "Failed")
        for c in p["spec"]["containers"]
    )
    return total - used


def check(github, pr, maintainers, gpu_free, evaluate):
    """Posts and returns (state, code); evaluate maps {path: bytes} to (compare.py exit code, ignored text)."""
    sha, number = pr["head"]["sha"], pr["number"]

    def report(state, code):
        github.status(sha, state, code)
        return state, code

    repository = (pr["head"].get("repo") or {}).get("full_name")
    if repository != pr["base"]["repo"]["full_name"]:
        return report("failure", "fork-rejected")
    data = [f["filename"] for f in github.files(number) if f["status"] != "removed" and DATA_FILES.fullmatch(f["filename"])]
    if not data:
        return report("success", "no-release-data")
    # A verdict is final for its commit: a later poll must not take a GPU again or change the answer.
    decided = {"passed": "success", "blocked": "failure"}
    previous = github.verdict(sha)
    if previous in decided:
        return decided[previous], previous
    if not approved(github.comments(number), sha, maintainers):
        return report("pending", "awaiting-approval")
    if not gpu_free:
        return report("pending", "no-gpu")
    try:
        contents = {path: github.content(path, sha) for path in data}
        if github.pull(number)["head"]["sha"] != sha:
            return "pending", "head-changed"
        code, _ = evaluate(contents)
        if github.pull(number)["head"]["sha"] != sha:
            return "pending", "head-changed"
    # The message may quote a model answer, so only the code leaves the cluster.
    except Exception as error:
        print(f"premerge: run failed: {type(error).__name__}", file=sys.stderr)
        return report("error", "run-failed")
    if code not in (0, 1):
        return report("error", "run-failed")
    return report("success", "passed") if code == 0 else report("failure", "blocked")


class GitHub:
    def __init__(self, repository, token):
        self.base, self.token = f"https://api.github.com/repos/{repository}", token

    def _call(self, path, body=None):
        headers = {"Accept": "application/vnd.github+json", "Authorization": f"Bearer {self.token}"}
        data = None if body is None else json.dumps(body).encode()
        with urllib.request.urlopen(urllib.request.Request(self.base + path, data, headers), timeout=30) as response:
            return json.load(response)

    def _pages(self, path):
        page, items = 1, []
        while True:
            batch = self._call(f"{path}{'&' if '?' in path else '?'}per_page=100&page={page}")
            items += batch
            if len(batch) < 100:
                return items
            page += 1

    def open_pulls(self):
        return self._pages("/pulls?state=open&base=main")

    def pull(self, number):
        return self._call(f"/pulls/{number}")

    def files(self, number):
        return self._pages(f"/pulls/{number}/files")

    def comments(self, number):
        return self._pages(f"/issues/{number}/comments")

    def content(self, path, sha):
        return base64.b64decode(self._call(f"/contents/{path}?ref={sha}")["content"])

    def _latest(self, sha):
        return next((s for s in self._call(f"/commits/{sha}/statuses?per_page=100") if s["context"] == CONTEXT), None)

    def verdict(self, sha):
        latest = self._latest(sha)
        return latest and latest["description"]

    def status(self, sha, state, description):
        # A repeated poll must not add a new status each time (GitHub caps them per commit).
        latest = self._latest(sha)
        if latest and (latest["state"], latest["description"]) == (state, description):
            return
        self._call(f"/statuses/{sha}", {"state": state, "description": description, "context": CONTEXT})


def command_evaluator(command):
    """Runs the command from main with the directory of candidate data files as its argument."""

    def evaluate(contents):
        with tempfile.TemporaryDirectory() as directory:
            for path, content in contents.items():
                target = pathlib.Path(directory) / path
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(content)
            # Output is discarded: judge rationales and answers must not reach the workflow log.
            env = {name: value for name, value in os.environ.items() if name != "GITHUB_TOKEN"}
            done = subprocess.run([*command, directory], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
        return done.returncode, ""

    return evaluate


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repository", required=True, help="owner/name")
    parser.add_argument("--maintainer", action="append", required=True)
    parser.add_argument("--needed-gpus", type=int, default=1)
    parser.add_argument("--evaluate", nargs=argparse.REMAINDER, required=True, help="command that tests a candidate; goes last")
    args = parser.parse_args()
    if not args.evaluate:
        parser.error("--evaluate needs a command")
    github = GitHub(args.repository, os.environ["GITHUB_TOKEN"])
    cluster = rollback.Cluster()
    failed = False
    for pr in github.open_pulls():
        try:
            # Counted per pull request: an earlier evaluation can run for hours.
            free = free_gpus(cluster.get("/api/v1/nodes"), cluster.get("/api/v1/pods"))
            state, code = check(github, pr, args.maintainer, free >= args.needed_gpus, command_evaluator(args.evaluate))
        # One broken pull request must not leave the later ones unchecked.
        except Exception as error:
            print(f"premerge: #{pr['number']} failed: {type(error).__name__}", file=sys.stderr)
            failed = True
            continue
        print(f"premerge: #{pr['number']} {state} {code}")
    if failed:
        sys.exit(1)


if __name__ == "__main__":
    main()
