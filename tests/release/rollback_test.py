#!/usr/bin/env python3
"""Automatic rollback with a fake cluster, repository and clock."""

import pathlib
import sys
import unittest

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
