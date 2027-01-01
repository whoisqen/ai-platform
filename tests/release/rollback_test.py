#!/usr/bin/env python3
"""Automatic rollback with a fake cluster, repository and clock."""

import base64
import http.client
import json
import os
import pathlib
import sys
import unittest
import urllib.error
from unittest import mock

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "models"))
import rollback  # noqa: E402

PROMETHEUS = ROOT / "platform" / "monitoring" / "prometheus" / "values.yaml"
CANARY_TEXT = (ROOT / "apps" / "gateway" / "canary.yaml").read_text(encoding="utf-8").replace("share: 0", "share: 10")
APP_TEXT = (ROOT / "clusters" / "local" / "apps" / "local-simulator.yaml").read_text(encoding="utf-8").replace("canaryHold: false", "canaryHold: true")


class Cluster:
    def __init__(self, log):
        self.log, self.automated, self.route, self.stale_reads = log, True, True, 0

    def refresh(self):
        self.log.append("refresh")

    def synced(self):
        """OutOfSync while Argo CD still sees the revision with the old share."""
        self.stale_reads -= 1
        return self.stale_reads < 0

    def set_auto_sync(self, enabled):
        self.log.append(f"auto-sync {enabled}")
        self.automated = enabled

    def delete_canary_route(self):
        self.log.append("delete route")
        self.route = False

    def sync(self, share_in_git):
        """What Argo CD does on any new commit: only an application with auto-sync is reconciled."""
        if self.automated:
            self.route = share_in_git > 0


class Repository:
    def __init__(self, log):
        self.log, self.merged_after, self.files = log, 0, {rollback.CANARY_FILE: CANARY_TEXT, rollback.STABLE_APP_FILE: APP_TEXT}
        self.proposed = None

    def read(self, path):
        return self.files[path]

    def open_pull_request(self, branch, title, files):
        self.log.append("pull request")
        self.proposed = files
        return 7

    def merged(self, number):
        self.merged_after -= 1
        return self.merged_after < 0


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


def healthy(**changes):
    return {"requests": 500, "error_ratio": 0.0, "stable_error_ratio": 0.0, "latency_ms": 800, "slo_ms": 1000, **changes}


class RollbackTest(unittest.TestCase):
    def setUp(self):
        self.log = []
        self.cluster, self.repository, self.clock = Cluster(self.log), Repository(self.log), Clock()

    def watch(self, sample, **options):
        return rollback.watch(sample, self.cluster, self.repository, clock=self.clock, sleep=self.clock.sleep, **options)

    def test_order_of_the_steps(self):
        self.repository.merged_after = 2
        self.assertEqual(self.watch(lambda: healthy(error_ratio=0.5)), "error-ratio")
        self.assertEqual(self.log, ["auto-sync False", "delete route", "pull request", "refresh", "auto-sync True"])

    def test_the_pull_request_sets_share_zero_and_releases_the_hold(self):
        self.watch(lambda: healthy(error_ratio=0.5))
        share = yaml.safe_load(self.repository.proposed[rollback.CANARY_FILE])["canary"]["share"]
        app = yaml.safe_load(self.repository.proposed[rollback.STABLE_APP_FILE])
        self.assertEqual(share, 0)
        self.assertIs(app["spec"]["source"]["helm"]["valuesObject"]["canaryHold"], False)

    def test_an_unrelated_commit_does_not_restore_the_share_before_the_merge(self):
        def merged(_number):
            self.cluster.sync(share_in_git=10)
            self.assertFalse(self.cluster.route)
            self.clock.now += 1
            return self.clock.now > 100

        self.repository.merged = merged
        self.watch(lambda: healthy(error_ratio=0.5))

    def test_sync_stays_off_until_the_merged_revision_is_seen(self):
        self.cluster.stale_reads = 3
        self.watch(lambda: healthy(error_ratio=0.5))
        self.assertLess(self.cluster.stale_reads, 0)
        self.assertEqual(self.log[-1], "auto-sync True")

    def test_traffic_returns_within_two_minutes(self):
        values = yaml.safe_load(PROMETHEUS.read_text(encoding="utf-8"))["prometheus"]
        scrape = int(values["server"]["global"]["scrape_interval"].removesuffix("s"))
        failing_from = 100.0
        # The metric shows the errors only after the next scrape.
        def sample():
            return healthy(error_ratio=0.5 if self.clock.now >= failing_from + scrape else 0.0)

        removed = []
        self.cluster.delete_canary_route = lambda: removed.append(self.clock.now)
        self.watch(sample)
        self.assertLessEqual(removed[0] - failing_from, 120)

    def test_healthy_canary_is_left_alone(self):
        self.assertIsNone(self.watch(healthy, iterations=3))
        self.assertEqual(self.log, [])

    def test_a_failed_metric_query_does_not_stop_the_watch(self):
        answers = iter([OSError("down"), healthy(error_ratio=0.5)])

        def sample():
            item = next(answers)
            if isinstance(item, Exception):
                raise item
            return item

        self.assertEqual(self.watch(sample), "error-ratio")


class RetryTest(unittest.TestCase):
    """One failed API call must not leave the canary serving or its sync off."""

    def test_every_step_is_retried_until_it_succeeds(self):
        for target, method in (("cluster", "set_auto_sync"), ("cluster", "delete_canary_route"), ("repository", "open_pull_request"),
                               ("cluster", "refresh"), ("cluster", "synced")):
            with self.subTest(method=method):
                log, clock = [], Clock()
                cluster, repository = Cluster(log), Repository(log)
                fake = cluster if target == "cluster" else repository
                real, failures = getattr(fake, method), [OSError("down")]

                def flaky(*args, real=real, failures=failures):
                    if failures:
                        raise failures.pop()
                    return real(*args)

                setattr(fake, method, flaky)
                outcome = rollback.watch(lambda: healthy(error_ratio=0.5), cluster, repository, clock=clock, sleep=clock.sleep)
                self.assertEqual(outcome, "error-ratio")
                self.assertFalse(failures)
                self.assertFalse(cluster.route)
                self.assertTrue(cluster.automated)
                self.assertIsNotNone(repository.proposed)


class BrokenReplyTest(unittest.TestCase):
    """A cut off or garbled reply must not end the rollback with the sync still off."""

    # json.load raises UnicodeDecodeError for a reply cut inside a character
    REPLIES = (http.client.IncompleteRead(b""), json.JSONDecodeError("not json", "<html>", 0),
               UnicodeDecodeError("utf-8", b"\xd0", 0, 1, "unexpected end of data"))

    def test_a_broken_reply_to_a_step_is_retried(self):
        for reply in self.REPLIES:
            with self.subTest(reply=type(reply).__name__):
                log, clock = [], Clock()
                cluster, repository = Cluster(log), Repository(log)
                real, failures = cluster.synced, [reply]

                def flaky():
                    if failures:
                        raise failures.pop()
                    return real()

                cluster.synced = flaky
                rollback.watch(lambda: healthy(error_ratio=0.5), cluster, repository, clock=clock, sleep=clock.sleep)
                self.assertTrue(cluster.automated)

    def test_a_broken_reply_while_waiting_for_the_merge_keeps_waiting(self):
        for reply in self.REPLIES:
            with self.subTest(reply=type(reply).__name__):
                repository = rollback.Repository("owner/name", "token")
                with mock.patch.object(repository, "_call", side_effect=reply):
                    self.assertFalse(repository.merged(7))

    def test_a_file_in_git_that_is_not_utf8_stops_the_script(self):
        repository = rollback.Repository("owner/name", "token")
        with mock.patch.object(repository, "_call", return_value={"content": base64.b64encode(b"\xff").decode()}):
            with self.assertRaises(ValueError) as stopped:
                repository.read("apps/gateway/canary.yaml")
        self.assertNotIsInstance(stopped.exception, rollback.API_ERRORS)


class FakeGitHub:
    """Only what open_pull_request calls; the chosen call fails once, before or after it took effect."""

    def __init__(self, failing, applied):
        self.failing, self.applied = failing, applied
        self.branches, self.pulls, self.files = set(), [], {("main", path): text for path, text in Repository([]).files.items()}

    def __call__(self, path, method="GET", body=None):
        fail = self.failing == (method, path.split("?")[0].split("/")[1])
        if fail:
            self.failing = None
            if not self.applied:
                raise OSError("down")
        result = self.handle(path, method, body)
        if fail:
            raise OSError("response lost")
        return result

    def handle(self, path, method, body):
        if path == "/git/ref/heads/main":
            return {"object": {"sha": "head"}}
        if path == "/git/refs":
            branch = body["ref"].removeprefix("refs/heads/")
            if branch in self.branches:
                raise urllib.error.HTTPError(path, 422, "exists", None, None)
            self.branches.add(branch)
            for file in (rollback.CANARY_FILE, rollback.STABLE_APP_FILE):
                self.files[branch, file] = self.files["main", file]
            return {}
        if path.startswith("/contents/"):
            file, _, branch = path.removeprefix("/contents/").partition("?ref=")
            if method == "PUT":
                self.files[body["branch"], file] = base64.b64decode(body["content"]).decode()
                return {}
            return {"sha": "blob", "content": base64.b64encode(self.files[branch, file].encode()).decode()}
        if method == "POST":
            self.pulls.append(body["head"])
            return {"number": len(self.pulls)}
        return [{"number": n + 1} for n, head in enumerate(self.pulls) if path.endswith(f":{head}&state=all")]


class ResumeTest(unittest.TestCase):
    def test_a_failure_halfway_leaves_one_branch_and_one_pull_request(self):
        for failing in (("POST", "git"), ("PUT", "contents"), ("POST", "pulls")):
            for applied in (False, True):
                with self.subTest(failing=failing, applied=applied):
                    log, clock = [], Clock()
                    github = FakeGitHub(failing, applied)
                    repository = rollback.Repository("owner/name", "token")
                    repository._call, repository.merged = github, lambda number: number == 1

                    def sleep(seconds):
                        clock.now += seconds
                        self.assertLess(clock.now, 1000, "the rollback does not finish")

                    with mock.patch.object(rollback.time, "time", lambda: clock.now):
                        rollback.watch(lambda: healthy(error_ratio=0.5), Cluster(log), repository, clock=clock, sleep=sleep)
                    self.assertEqual((len(github.branches), len(github.pulls)), (1, 1))
                    (branch,) = github.branches
                    self.assertIn("share: 0", github.files[branch, rollback.CANARY_FILE])


def run_script(manifest, environment):
    """Runs the script of the manifest with a fake download; returns the subprocess calls."""
    document = [d for d in yaml.safe_load_all(manifest.read_text(encoding="utf-8")) if d][-1]
    spec = document["spec"].get("workflowSpec", document["spec"])
    (script,) = [t["script"] for t in spec["templates"] if "script" in t]
    calls = []

    def run(command, **options):
        calls.append((command, options.get("env")))
        return mock.Mock(returncode=0)

    with mock.patch.dict(os.environ, {"GITHUB_TOKEN": "token", **environment}), mock.patch("urllib.request.urlopen", **{"return_value.__enter__.return_value.read.return_value": b""}), \
            mock.patch("tarfile.open"), mock.patch("os.listdir", return_value=["repo"]), mock.patch("os.chdir"), \
            mock.patch("subprocess.run", run):
        try:
            exec(script["source"], {})
        except SystemExit:
            pass
    return script, calls


class ScriptTest(unittest.TestCase):
    def test_parameters_reach_the_script_as_data_and_pip_gets_no_token(self):
        query = 'sum(x{a="b"}) """ \\d'
        script, calls = run_script(ROOT / "platform" / "automation" / "model-release" / "rollback.yaml",
                                   {"REPOSITORY": "o/r", "SLO_MS": "900", "REQUESTS_QUERY": query, "ERROR_RATIO_QUERY": "e",
                                    "STABLE_ERROR_RATIO_QUERY": "s", "LATENCY_MS_QUERY": "l"})
        self.assertNotIn("{{", script["source"])
        (_, pip_env), (command, _) = calls
        self.assertNotIn("GITHUB_TOKEN", pip_env)
        self.assertEqual(command[command.index("--requests-query") + 1], query)


class ManifestTest(unittest.TestCase):
    def test_root_ignores_only_the_sync_policy_of_model_canary(self):
        root = yaml.safe_load((ROOT / "clusters" / "local" / "root.yaml").read_text(encoding="utf-8"))["spec"]
        self.assertEqual(
            root["ignoreDifferences"],
            [{"group": "argoproj.io", "kind": "Application", "name": "model-canary", "jsonPointers": ["/spec/syncPolicy"]}],
        )
        self.assertIn("RespectIgnoreDifferences=true", root["syncPolicy"]["syncOptions"])


if __name__ == "__main__":
    unittest.main()
