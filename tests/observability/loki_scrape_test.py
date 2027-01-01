"""Offline checks of the Prometheus to Loki wiring (004 T006); no helm or cluster needed."""
import pathlib
import unittest

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
MONITORING = ROOT / "platform" / "monitoring"


def load(path):
    return list(yaml.safe_load_all((MONITORING / path).read_text()))


class LokiScrapeTest(unittest.TestCase):
    def test_prometheus_scrapes_loki(self):
        config = load("prometheus/values.yaml")[0]["prometheus"]["serverFiles"]["prometheus.yml"]
        jobs = {job["job_name"]: job for job in config["scrape_configs"]}
        self.assertIn("loki", jobs)
        self.assertEqual(
            jobs["loki"]["static_configs"],
            [{"targets": ["loki.monitoring.svc:3100"], "labels": {"namespace": "monitoring"}}],
        )

    def test_prometheus_may_reach_only_the_loki_http_port(self):
        policy = next(p for p in load("prometheus/network-policy.yaml") if p["metadata"]["name"] == "prometheus")
        to_loki = {"podSelector": {"matchLabels": {"app.kubernetes.io/name": "loki", "app.kubernetes.io/instance": "loki"}}}
        ports = [r["ports"] for r in policy["spec"]["egress"] if r.get("to") == [to_loki]]
        self.assertEqual(ports, [[{"protocol": "TCP", "port": 3100}]])

    # CVE-2026-111019: no confirmed fixed version, and a Viewer is enough to exploit it.
    def test_grafana_has_no_loki_data_source(self):
        values = load("grafana/values.yaml")[0]["grafana"]
        types = [s["type"] for f in values["datasources"].values() for s in f["datasources"]]
        self.assertNotIn("loki", types)


if __name__ == "__main__":
    unittest.main()
