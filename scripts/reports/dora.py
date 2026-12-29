#!/usr/bin/env python3
"""Four DORA metrics from GitHub pull requests.

Argo CD deploys main, so a pull request merged into main stands for a deployment (a proxy).
A revert, found by "Reverts owner/repo#N" or "This reverts commit <sha>", marks a failed one.
"""

import argparse
import json
import os
import re
import statistics
import sys
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

API = "https://api.github.com"
DEFINITION = (
    "proxy: a deployment is a pull request merged into the branch; "
    "a failed deployment is one that was later reverted"
)


class ReportError(Exception):
    pass


def when(value):
    moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def hours(start, end):
    return (end - start).total_seconds() / 3600


def median(values):
    return round(statistics.median(values), 2) if values else None


def revert_references(repository, pull, commits):
    """Pull request numbers and commit SHAs that this pull request says it reverts."""
    texts = [pull.get("body") or ""] + [c["commit"]["message"] for c in commits]
    text = "\n".join(texts)
    numbers = {int(n) for n in re.findall(rf"\bReverts {re.escape(repository)}#(\d+)", text, re.IGNORECASE)}
    shas = set(re.findall(r"\bThis reverts commit ([0-9a-f]{7,40})\b", text))
    return numbers, shas


def find_by_sha(sha, pulls, commits):
    for pull in pulls:
        own = [pull.get("merge_commit_sha") or ""] + [c["sha"] for c in commits.get(str(pull["number"]), [])]
        if any(candidate.startswith(sha) for candidate in own):
            return pull["number"]
    return None


def metrics(data, since, until, branch="main"):
    repository, commits = data["repository"], data["commits"]
    merged = {
        p["number"]: p for p in data["pulls"]
        if p.get("merged_at") and p["base"]["ref"] == branch
    }
    # A reference to a pull request or commit marks a revert even if the target is not in the data.
    reverts, dangling = {}, set()
    for number, pull in merged.items():
        numbers, shas = revert_references(repository, pull, commits.get(str(number), []))
        by_sha = {find_by_sha(sha, merged.values(), commits) for sha in shas}
        if numbers - merged.keys() or None in by_sha:
            dangling.add(number)
        reverts[number] = {n for n in numbers | by_sha if n in merged and n != number}
    depths = {}

    def depth(number):
        """0 for a change, 1 for its revert, 2 for the re-apply, and so on."""
        if number not in depths:
            depths[number] = 0  # stops a reference cycle
            below = [depth(target) for target in reverts[number]]
            depths[number] = 1 + max(below) if below else int(number in dangling)
        return depths[number]

    def inside(number):
        return since <= when(merged[number]["merged_at"]) < until

    deployed = [n for n in merged if inside(n)]
    lead_times = []
    for number in deployed:
        dates = [when(c["commit"]["author"]["date"]) for c in commits.get(str(number), [])]
        if dates:
            lead_times.append(hours(min(dates), when(merged[number]["merged_at"])))
    # Reverting an odd depth re-applies a change, so it is neither a failure nor a restore.
    restores = {number: {t for t in targets if depth(t) % 2 == 0} for number, targets in reverts.items()}
    failed = {t for targets in restores.values() for t in targets if t in deployed}
    restore_times = [
        hours(when(merged[target]["merged_at"]), when(merged[number]["merged_at"]))
        for number, targets in restores.items() if inside(number)
        for target in targets
    ]
    days = (until - since).total_seconds() / 86400
    return {
        "deployments": len(deployed),
        "deployment_frequency_per_day": round(len(deployed) / days, 3),
        "lead_time_hours_median": median(lead_times),
        "change_failure_rate": round(len(failed) / len(deployed), 3) if deployed else None,
        "time_to_restore_hours_median": median(restore_times),
    }


def github_get(token):
    """Returns get(url) -> (decoded JSON, next page URL or None)."""

    def get(url):
        headers = {"Accept": "application/vnd.github+json", "User-Agent": "dora-report"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=30) as response:
            link = re.search(r'<([^>]+)>;\s*rel="next"', response.headers.get("Link") or "")
            following = link.group(1) if link else None
            if following and not following.startswith(API + "/"):
                raise ReportError("GitHub API returned a next page outside the API host")
            return json.load(response), following

    return get


def pages(get, url):
    while url:
        items, url = get(url)
        yield from items


def lookup(get, url):
    """Items behind a reference from a pull request text, which may point to nothing."""
    try:
        items, following = get(url)
    except urllib.error.HTTPError as error:
        if error.code in (404, 422):
            return []
        raise
    if not isinstance(items, list):
        return [items]
    return items + list(pages(get, following))


def pull_commits(get, base, number):
    return list(pages(get, f"{base}/pulls/{number}/commits?per_page=100"))


def fetch(repository, branch, since, get):
    """Collects the pull requests and commits needed for the window starting at since."""
    base = f"{API}/repos/{repository}"
    pulls = {}
    listing = f"{base}/pulls?state=closed&base={branch}&sort=updated&direction=desc&per_page=100"
    for pull in pages(get, listing):
        # A merge updates the pull request, so nothing further down was merged in the window.
        if when(pull["updated_at"]) < since:
            break
        pulls[pull["number"]] = pull
    commits, queue = {}, []

    def follow(number):
        """Loads the commits of a merged pull request once and queues its own references."""
        pull = pulls[number]
        if str(number) not in commits and pull.get("merged_at") and pull["base"]["ref"] == branch:
            commits[str(number)] = pull_commits(get, base, number)
            queue.append(number)

    for number, pull in list(pulls.items()):
        if pull.get("merged_at") and when(pull["merged_at"]) >= since:
            follow(number)
    # Revert chains can leave the window, so the references of referenced pull requests count too.
    while queue:
        number = queue.pop()
        numbers, shas = revert_references(repository, pulls[number], commits[str(number)])
        for target in numbers:
            if target not in pulls:
                for found in lookup(get, f"{base}/pulls/{target}"):
                    pulls[target] = found
            if target in pulls:
                follow(target)
        for sha in shas:
            match = find_by_sha(sha, pulls.values(), commits)
            if match is not None:
                follow(match)
                continue
            for found in lookup(get, f"{base}/commits/{sha}/pulls"):
                pulls.setdefault(found["number"], found)
                # The commit may be an inner one, so the match needs the commit list.
                follow(found["number"])
    return {"repository": repository, "pulls": list(pulls.values()), "commits": commits}


def parse_arguments(argv):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--repo", help="owner/name; GITHUB_TOKEN is used if set")
    source.add_argument("--input", help="recorded JSON with repository, pulls and commits")
    parser.add_argument("--branch", default="main")
    parser.add_argument("--days", type=int, default=30, help="window length if --since is not set")
    parser.add_argument("--since", type=when, help="ISO date, inclusive")
    parser.add_argument("--until", type=when, help="ISO date, exclusive; default now")
    return parser.parse_args(argv)


def report(args):
    until = args.until or datetime.now(timezone.utc)
    since = args.since or until - timedelta(days=args.days)
    if since >= until:
        raise ReportError("the window is empty: --since must be before --until")
    if args.input:
        with open(args.input, encoding="utf-8") as source:
            data = json.load(source)
    else:
        if not re.fullmatch(r"[\w.-]+/[\w.-]+", args.repo):
            raise ReportError(f"--repo must be owner/name, got {args.repo!r}")
        data = fetch(args.repo, args.branch, since, github_get(os.environ.get("GITHUB_TOKEN")))
    return {
        "repository": data["repository"],
        "branch": args.branch,
        "since": since.isoformat(),
        "until": until.isoformat(),
        "definition": DEFINITION,
        "metrics": metrics(data, since, until, args.branch),
    }


def main(argv=None):
    args = parse_arguments(argv)
    try:
        result = report(args)
    except urllib.error.HTTPError as error:
        print(f"dora: GitHub API request failed: {error.code} {error.reason} for {error.url}", file=sys.stderr)
        return 1
    except (ReportError, OSError, ValueError, KeyError, TypeError) as error:
        print(f"dora: {type(error).__name__}: {error}", file=sys.stderr)
        return 1
    json.dump(result, sys.stdout, indent=2)
    print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
