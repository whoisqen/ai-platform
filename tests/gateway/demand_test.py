#!/usr/bin/env python3
"""Requests to a switched-off model are counted at the gateway and wake it (006 T013); tool checks need promtool and helm."""

import pathlib
import re
import shutil
import subprocess
import tempfile
import unittest

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
METRICS = ROOT / "apps" / "gateway" / "metrics.yaml"
ROUTES = ROOT / "apps" / "gateway" / "routes.yaml"
COUNTER = "gen_ai_server_request_duration_seconds_count"


def demand():
    return yaml.safe_load(METRICS.read_text(encoding="utf-8"))["demand"]


def series(model, instance="a", error=None):
    labels = f'namespace="envoy-gateway-system",gen_ai_original_model="{model}",instance="{instance}"'
    if error:
        labels += f',error_type="{error}"'
    return f"{COUNTER}{{{labels}}}"


class MetricsTest(unittest.TestCase):
    def test_only_deepseek_is_started_by_requests(self):
        # FR-003: the closed pool and the code pool are replaced, not started
        self.assertEqual(list(demand()), ["deepseek"])

    def test_every_public_name_of_the_backend_is_counted(self):
        models = yaml.safe_load(ROUTES.read_text(encoding="utf-8"))["departments"]["models"]
        for backend, entry in demand().items():
            wanted = sorted(m["name"] for m in models if m["backend"] == backend)
            found = set(re.findall(r'gen_ai_original_model=~"([^"]+)"', entry["query"]))
            self.assertEqual([sorted(f.split("|")) for f in found], [wanted], backend)


@unittest.skipUnless(shutil.which("promtool"), "promtool is not on PATH")
class QueryTest(unittest.TestCase):
    def promtool(self, inputs, checks):
        """checks: (minute, expected number of recent requests, or None for no series)."""
        query = demand()["deepseek"]["query"]
        tests = [{"expr": query, "eval_time": f"{minute}m",
                  "exp_samples": [] if value is None else [{"labels": "{}", "value": value}]} for minute, value in checks]
        with tempfile.TemporaryDirectory() as folder:
            path = pathlib.Path(folder) / "test.yaml"
            path.write_text(yaml.safe_dump({"rule_files": [], "evaluation_interval": "1m", "tests": [{
                "interval": "1m", "promql_expr_test": tests,
                "input_series": [{"series": name, "values": values} for name, values in inputs]}]}), encoding="utf-8")
            result = subprocess.run(["promtool", "test", "rules", str(path)], capture_output=True, encoding="utf-8",
                                    timeout=60, check=False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_the_first_request_counts_and_then_expires(self):
        self.promtool([(series("code"), "_ _ _ 1+0x20")], [(3, 1), (10, 0)])

    def test_both_names_and_every_gateway_pod_add_up(self):
        self.promtool([(series("code"), "1+0x5 3+0x10"), (series("reasoning", "b"), "_x5 _ 1+0x10")], [(6, 3), (15, 0)])

    def test_other_models_and_refused_requests_do_not_count(self):
        self.promtool([(series("general"), "_ 5+0x10"), (series("qwen-closed"), "_ 5+0x10"),
                       (series("code", error="_OTHER"), "_ 5+0x10")], [(2, None)])

    def test_a_counter_reset_is_not_negative(self):
        self.promtool([(series("code"), "7+0x5 0+0x10")], [(6, 0)])


@unittest.skipUnless(shutil.which("helm"), "helm is not on PATH")
class TriggerTest(unittest.TestCase):
    def triggers(self, record):
        args = ["helm", "template", record, str(ROOT / "serving" / "chart"), "--namespace", "models",
                "-f", str(ROOT / "serving" / "catalog" / "prod" / f"{record}.yaml"),
                "-f", str(ROOT / "serving" / "schedule.yaml"), "-f", str(METRICS), "--set", "autoscaling.enabled=true"]
        result = subprocess.run(args, capture_output=True, encoding="utf-8", timeout=60, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        (spec,) = [d["spec"] for d in yaml.safe_load_all(result.stdout) if d and d["kind"] == "ScaledObject"]
        return [t["metadata"] for t in spec["triggers"] if COUNTER in t["metadata"].get("query", "")]

    def test_deepseek_wakes_on_demand_without_extra_replicas(self):
        (trigger,) = self.triggers("deepseek")
        self.assertEqual(trigger["query"], demand()["deepseek"]["query"])
        self.assertEqual((trigger["activationThreshold"], trigger["threshold"]), ("0", "1000000000"))

    def test_other_models_have_no_demand_trigger(self):
        for record in ("qwen-closed", "qwen-shared"):
            self.assertEqual(self.triggers(record), [], record)


if __name__ == "__main__":
    unittest.main()
