#!/usr/bin/env python3
"""Prod values of the monitoring charts (004 T005, T006, T008, T010, T013); needs helm, no cluster."""

import pathlib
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


if __name__ == "__main__":
    unittest.main()
