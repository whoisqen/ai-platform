#!/usr/bin/env python3
"""Checks SLO definitions against the indicator list and evaluates their queries with promtool."""

import pathlib
import subprocess
import sys
import tempfile
import unittest

import yaml

HERE = pathlib.Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(HERE.parent / "dashboards"))

from dashboards_test import README, query_metrics, readme_indicators  # noqa: E402

SCHEDULE = HERE.parent.parent / "serving" / "schedule.yaml"

# Sample series and the expected query value per SLO.
SAMPLES = {
    "deployment-availability": (
        ['kube_deployment_status_replicas_available{namespace="a", deployment="up"}', "2x20"],
        1,
    ),
    "statefulset-availability": (
        ['kube_statefulset_status_replicas_available{namespace="a", statefulset="down"}', "0x20"],
        0,
    ),
    "database-availability": (
        ['kube_poddisruptionbudget_status_current_healthy{namespace="a", poddisruptionbudget="pg-primary"}', "1x20"],
        1,
    ),
    "chat-first-token": (
        ['gen_ai_server_time_to_first_token_seconds_bucket{le="1.5"}', "0+10x20"],
        1.425,
    ),
}
# The histogram sample needs its other buckets.
EXTRA_SERIES = {
    "chat-first-token": [
        ['gen_ai_server_time_to_first_token_seconds_bucket{le="+Inf"}', "0+10x20"],
        ['gen_ai_server_time_to_first_token_seconds_bucket{le="0"}', "0x20"],
    ],
}


class SloTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.slos = [
            slo
            for path in sorted(HERE.glob("*.yaml"))
            for slo in yaml.safe_load(path.read_text(encoding="utf-8"))["slos"]
        ]
        cls.indicators = readme_indicators(README.read_text(encoding="utf-8"))

    def test_availability_and_latency_exist(self):
        self.assertEqual({s["name"] for s in self.slos}, set(SAMPLES))

    def test_targets(self):
        for slo in self.slos:
            with self.subTest(slo["name"]):
                self.assertEqual(slo["window"], "30d")
                if slo["name"].endswith("-availability"):
                    self.assertEqual(slo["objective"], 0.99)
                else:
                    self.assertEqual((slo["quantile"], slo["thresholdSeconds"]), (0.95, 1.5))

    def test_indicators_and_metrics_are_listed(self):
        for slo in self.slos:
            with self.subTest(slo["name"]):
                self.assertIn(slo["indicator"], self.indicators)
                known = self.indicators[slo["indicator"]]["metrics"]
                self.assertEqual(query_metrics(slo["query"]) - known, set())

    def test_working_hours_follow_the_schedule(self):
        schedule = yaml.safe_load(SCHEDULE.read_text(encoding="utf-8"))["schedule"]
        for slo in self.slos:
            with self.subTest(slo["name"]):
                hours = slo["workingHours"]
                self.assertEqual(hours["timezone"], schedule["timezone"])
                self.assertEqual(hours["days"], schedule["workdays"])
                # the schedule has no start of the working day, so both ends are pinned here
                self.assertEqual((hours["from"], hours["to"]), ("09:00", "19:00"))
                self.assertEqual(hours["to"], schedule["dayEnd"])

    def test_queries_evaluate(self):
        for slo in self.slos:
            with self.subTest(slo["name"]), tempfile.TemporaryDirectory() as tmp:
                series, expected = SAMPLES[slo["name"]]
                inputs = [series, *EXTRA_SERIES.get(slo["name"], [])]
                work = pathlib.Path(tmp)
                rules = {"groups": [{"name": "slo", "rules": [{"record": "slo:value", "expr": slo["query"]}]}]}
                (work / "rules.yaml").write_text(yaml.safe_dump(rules))
                test = {
                    "rule_files": ["rules.yaml"],
                    "evaluation_interval": "1m",
                    "tests": [{
                        "interval": "1m",
                        "input_series": [{"series": s, "values": v} for s, v in inputs],
                        "promql_expr_test": [{
                            "expr": f"count(abs(slo:value - {expected}) < 0.001)",
                            "eval_time": "10m",
                            "exp_samples": [{"labels": "{}", "value": 1}],
                        }],
                    }],
                }
                (work / "test.yaml").write_text(yaml.safe_dump(test))
                done = subprocess.run(
                    ["promtool", "test", "rules", str(work / "test.yaml")], capture_output=True, text=True
                )
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)


if __name__ == "__main__":
    unittest.main()
