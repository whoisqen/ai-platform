#!/usr/bin/env python3
"""Prod values of the monitoring charts (004 T005, T006, T008, T010, T013); needs helm, no cluster."""

import pathlib
import re
import shutil
import subprocess
import tempfile
import unittest

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
MONITORING = ROOT / "platform" / "monitoring"


def load(path):
    return yaml.safe_load((MONITORING / path).read_text(encoding="utf-8"))


def render(chart, *values, namespace="monitoring"):
    """Renders the own templates of a chart, so no chart repository is needed."""
    with tempfile.TemporaryDirectory() as directory:
        copy = pathlib.Path(directory) / "chart"
        shutil.copytree(MONITORING / chart, copy, ignore=shutil.ignore_patterns("charts", "Chart.lock"))
        metadata = yaml.safe_load((copy / "Chart.yaml").read_text(encoding="utf-8"))
        metadata.pop("dependencies", None)
        # reads the defaults of the dependency; make test-datadog covers it
        (copy / "templates" / "guard.yaml").unlink(missing_ok=True)
        (copy / "Chart.yaml").write_text(yaml.safe_dump(metadata), encoding="utf-8")
        arguments = ["helm", "template", chart, str(copy), "--namespace", namespace]
        for name in values:
            arguments += ["--values", str(copy / name)]
        result = subprocess.run(arguments, capture_output=True, encoding="utf-8", check=False)
    assert result.returncode == 0, result.stderr
    return [d for d in yaml.safe_load_all(result.stdout) if d]


def external_secrets(documents):
    """Returns {Secret name: {key: (path, property)}}."""
    found = {}
    for document in (d for d in documents if d["kind"] == "ExternalSecret"):
        spec = document["spec"]
        assert spec["secretStoreRef"] == {"kind": "SecretStore", "name": "openbao"}, spec
        # the admission policy of platform/security/external-secrets allows at most 2m
        assert spec["refreshInterval"] == "1m", spec
        annotations = document["metadata"]["annotations"]
        assert annotations["argocd.argoproj.io/sync-options"] == "SkipDryRunOnMissingResource=true"
        found[spec["target"]["name"]] = {
            item["secretKey"]: (item["remoteRef"]["key"], item["remoteRef"]["property"]) for item in spec["data"]
        }
    return found


def paths(folder, name, *keys):
    return {key: (f"{folder}/{name}", key) for key in keys}


class Secrets(unittest.TestCase):
    def test_alertmanager_receivers_come_from_openbao_in_prod(self):
        found = external_secrets(render("alertmanager", "values.yaml", "values-prod.yaml"))
        self.assertEqual(found, {"alertmanager-receivers": paths(
            "monitoring", "alertmanager-receivers", "oncall-url", "jira-user", "jira-token")})

    def test_the_local_alertmanager_needs_no_secret_store(self):
        self.assertEqual(external_secrets(render("alertmanager", "values.yaml")), {})

    def test_datadog_keys_come_from_openbao(self):
        found = external_secrets(render("datadog", "values.yaml", namespace="datadog"))
        self.assertEqual(found, {
            "datadog-api-key": paths("datadog", "datadog-api-key", "api-key"),
            "datadog-cluster-agent-token": paths("datadog", "datadog-cluster-agent-token", "token"),
        })

def gibibytes(value):
    assert value.endswith(("Gi", "GB")), value
    return int(value[:-2])


class Sizing(unittest.TestCase):
    def test_prometheus_keeps_a_day_on_a_larger_volume(self):
        base, prod = (load(f"prometheus/{name}")["prometheus"]["server"] for name in ("values.yaml", "values-prod.yaml"))
        # research.md: history lives in Datadog, Prometheus keeps 24 hours
        self.assertEqual({**base, **prod}["retention"], "24h")
        volume = gibibytes(prod["persistentVolume"]["size"])
        self.assertGreater(volume, gibibytes(base["persistentVolume"]["size"]))
        self.assertLess(gibibytes(prod["retentionSize"]), volume)
        self.assertGreater(gibibytes(prod["resources"]["limits"]["memory"]), gibibytes(base["resources"]["limits"]["memory"]))

    def test_loki_has_a_larger_volume_in_prod(self):
        base, prod = (load(f"loki/{name}")["loki"]["singleBinary"] for name in ("values.yaml", "values-prod.yaml"))
        self.assertGreater(gibibytes(prod["persistence"]["size"]), gibibytes(base["persistence"]["size"]))

def alert_metrics():
    """Returns the metric names that alert and recording expressions read, without recorded ones."""
    names, recorded = set(), set()
    for path in sorted((ROOT / "observability" / "alerts").glob("*.yaml")):
        for group in yaml.safe_load(path.read_text(encoding="utf-8"))["groups"]:
            for rule in group["rules"]:
                recorded.add(rule.get("record"))
                text = re.sub(r'"[^"]*"|\{[^}]*\}|\[[^\]]*\]', "", rule["expr"])
                text = re.sub(r"\b(by|on|without|ignoring|group_left|group_right)\s*\([^)]*\)", " ", text)
                for name in re.findall(r"(?<![\w:.])([A-Za-z_][\w:]*)\b(?!\s*\()", text):
                    if name not in {"and", "or", "unless", "by", "on", "without", "ignoring", "group_left", "bool", "offset"}:
                        names.add(name)
    return names - recorded - {"ALERTS"}


# metric name prefix -> scrape jobs that expose it
SOURCES = {
    "kube_": ["kube-state-metrics"],
    "vllm:": ["deepseek", "qwen-shared", "qwen-closed", "qwen-code"],
    "DCGM_": ["dcgm-exporter"],
    "indexer_": ["indexer"],
    "gen_ai_": ["model-gateway"],
    "keda_": ["keda-operator"],
}


def jobs():
    config = load("prometheus/values.yaml")["prometheus"]["serverFiles"]["prometheus.yml"]
    return {job["job_name"]: job for job in config["scrape_configs"]}


class Sources(unittest.TestCase):
    def test_every_alert_metric_has_a_scrape_job(self):
        found = alert_metrics()
        self.assertIn("DCGM_FI_DEV_GPU_UTIL", found)
        for name in sorted(found - {"up"}):
            sources = [job for prefix, names in SOURCES.items() if name.startswith(prefix) for job in names]
            self.assertTrue(sources, f"{name}: no known source")
            self.assertLessEqual(set(sources), set(jobs()), f"{name}: scrape job is missing")

    def test_every_scraped_pod_is_reachable_and_labelled(self):
        policy = next(p for p in yaml.safe_load_all((MONITORING / "prometheus/network-policy.yaml").read_text())
                      if p["metadata"]["name"] == "prometheus")
        open_ports = {
            (peer.get("namespaceSelector", {}).get("matchLabels", {}).get("kubernetes.io/metadata.name"), port["port"])
            for rule in policy["spec"]["egress"] for peer in rule.get("to", []) for port in rule["ports"]
        }
        for name in ["dcgm-exporter", "indexer", "deepseek", "qwen-shared", "qwen-closed", "qwen-code"]:
            (lookup,) = jobs()[name]["dns_sd_configs"]
            namespace = lookup["names"][0].split(".")[1]
            self.assertIn((namespace, lookup["port"]), open_ports, name)
            self.assertIn({"target_label": "namespace", "replacement": namespace}, jobs()[name]["relabel_configs"])

    def test_the_node_pool_label_is_exposed_for_the_idle_alert(self):
        metrics = load("prometheus/values.yaml")["prometheus"]["kube-state-metrics"]
        self.assertIn("nodes", metrics["collectors"])
        self.assertEqual(metrics["metricLabelsAllowlist"], ["nodes=[ai-platform/pool]"])

    def test_dcgm_exporter_has_a_headless_service_for_every_replica(self):
        template = ROOT / "platform" / "gpu" / "gpu-operator" / "templates" / "metrics-service.yaml"
        service = yaml.safe_load(template.read_text(encoding="utf-8"))
        self.assertEqual(service["spec"]["clusterIP"], "None")
        self.assertEqual(service["spec"]["selector"], {"app": "nvidia-dcgm-exporter"})
        (lookup,) = jobs()["dcgm-exporter"]["dns_sd_configs"]
        self.assertEqual(lookup["names"], [f"{service['metadata']['name']}.gpu-operator.svc.cluster.local"])

class AccessLog(unittest.TestCase):
    """004 T010: the gateway access log goes to object storage in prod."""

    @classmethod
    def setUpClass(cls):
        cls.documents = render("access-log", "values.yaml", "values-prod.yaml", namespace="log-collector")

    def test_the_upload_is_on_with_a_placeholder_storage(self):
        (config,) = [d for d in self.documents if d["kind"] == "ConfigMap"]
        sink = yaml.safe_load(config["data"]["s3.yaml"])["sinks"]["access_s3"]
        self.assertEqual(sink["endpoint"], "https://storage.example.invalid")
        self.assertEqual(sink["bucket"], "example-access-log")

    def test_the_storage_is_opened_by_name(self):
        (policy,) = [d for d in self.documents if d["kind"] == "CiliumNetworkPolicy"]
        self.assertEqual(policy["spec"]["endpointSelector"], {"matchLabels": {"app.kubernetes.io/name": "log-collector"}})
        names = [n["matchName"] for rule in policy["spec"]["egress"] for n in rule.get("toFQDNs", [])]
        self.assertEqual(names, ["storage.example.invalid"])

    def test_the_upload_key_comes_from_openbao(self):
        self.assertEqual(external_secrets(self.documents), {"access-log-s3": paths(
            "log-collector", "access-log-s3", "access-key-id", "secret-access-key")})


if __name__ == "__main__":
    unittest.main()
