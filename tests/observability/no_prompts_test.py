#!/usr/bin/env python3
"""A control phrase sent to a test service must not appear in logs or metrics (004 T004, FR-002, SC-004)."""

import base64
import json
import os
import pathlib
import subprocess
import time
import unittest
import urllib.parse
import urllib.request
import uuid

import yaml

REPO = pathlib.Path(__file__).resolve().parents[2]
PHRASE = "контрольна фраза zebra quartz"
PROMETHEUS = "/api/v1/namespaces/monitoring/services/http:prometheus:9090/proxy/api/v1/series?match%5B%5D=%7B__name__%21%3D%22%22%7D"


def contains_phrase(text, phrase):
    forms = [phrase, json.dumps(phrase)[1:-1], urllib.parse.quote(phrase), urllib.parse.quote_plus(phrase),
             base64.b64encode(phrase.encode()).decode().rstrip("=")]
    lowered = text.casefold()
    return any(form.casefold() in lowered for form in forms)


def leaks(sources, phrase):
    return sorted(name for name, text in sources.items() if contains_phrase(text, phrase))


def kubectl(*args):
    return subprocess.run(["kubectl", *args], capture_output=True, encoding="utf-8", check=True).stdout


def collect(run):
    """Returns the logs of every container and the series that Prometheus holds, by source name."""
    sources = {}
    for item in json.loads(run("get", "pods", "--all-namespaces", "--output=json"))["items"]:
        namespace, name = item["metadata"]["namespace"], item["metadata"]["name"]
        spec = item["spec"]
        for container in spec.get("initContainers", []) + spec["containers"]:
            args = ("logs", f"--namespace={namespace}", name, f"--container={container['name']}")
            sources[f"logs {namespace}/{name}/{container['name']}"] = run(*args)
    series = json.loads(run("get", "--raw", PROMETHEUS))
    assert series["status"] == "success" and series["data"], "Prometheus returned no series"
    assert any(text.strip() for text in sources.values()), "no container logs were read"
    # Without ASCII escapes, so that a Cyrillic label value stays readable.
    sources["metrics"] = json.dumps(series["data"], ensure_ascii=False)
    return sources


def send(url, model, phrase, token=None):
    body = json.dumps({"model": model, "messages": [{"role": "user", "content": phrase}]}).encode()
    headers = {"Content-Type": "application/json", **({"Authorization": f"Bearer {token}"} if token else {})}
    # urlopen raises on an error status, so a rejected request cannot pass the test.
    with urllib.request.urlopen(urllib.request.Request(url, body, headers), timeout=600) as response:
        response.read()


class ScannerTest(unittest.TestCase):
    def test_finds_the_phrase_in_the_encodings_that_logs_use(self):
        for text in (
            f"msg: {PHRASE}",
            f"msg: {PHRASE.upper()}",
            json.dumps({"content": PHRASE}),
            "GET /?q=" + urllib.parse.quote(PHRASE),
            "GET /?q=" + urllib.parse.quote_plus(PHRASE),
            "body=" + base64.b64encode(PHRASE.encode()).decode(),
        ):
            self.assertTrue(contains_phrase(text, PHRASE), text)

    def test_ignores_text_without_the_phrase(self):
        self.assertFalse(contains_phrase("POST /v1/chat/completions 200 512 bytes", PHRASE))


class CollectorTest(unittest.TestCase):
    """The cluster reader against a fake kubectl."""

    def fake(self, log="ready", label="200"):
        def run(*args):
            if args[0] == "get" and args[1] == "pods":
                return json.dumps({"items": [{
                    "metadata": {"namespace": "models", "name": "sim-0"},
                    "spec": {"initContainers": [{"name": "init"}], "containers": [{"name": "server"}]},
                }]})
            if args[0] == "logs":
                return log
            return json.dumps({"status": "success", "data": [{"__name__": "requests_total", "path": label}]})
        return run

    def test_reads_every_container_and_the_metric_labels(self):
        sources = collect(self.fake())
        self.assertEqual(sorted(sources), ["logs models/sim-0/init", "logs models/sim-0/server", "metrics"])
        self.assertEqual(leaks(sources, PHRASE), [])

    def test_names_the_source_that_holds_the_phrase(self):
        self.assertEqual(leaks(collect(self.fake(label=PHRASE)), PHRASE), ["metrics"])
        self.assertIn("logs models/sim-0/server", leaks(collect(self.fake(log=f"got {PHRASE}")), PHRASE))

    def test_an_empty_cluster_is_an_error_not_a_pass(self):
        with self.assertRaises(AssertionError):
            collect(lambda *args: json.dumps({"items": [], "status": "success", "data": []}))


class ConfigTest(unittest.TestCase):
    """What the manifests already promise, checked without a cluster."""

    def values(self, chart):
        return yaml.safe_load((REPO / "platform" / "monitoring" / chart / "values.yaml").read_text(encoding="utf-8"))

    def test_datadog_collects_no_logs_or_traces(self):
        datadog = self.values("datadog")["datadog"]["datadog"]
        self.assertEqual(datadog["logs"], {"enabled": False, "containerCollectAll": False})
        self.assertIs(datadog["apm"]["portEnabled"], False)
        self.assertIs(datadog["apm"]["socketEnabled"], False)

    def test_loki_does_not_log_query_texts(self):
        self.assertEqual(self.values("loki")["loki"]["loki"]["server"]["log_level"], "warn")


@unittest.skipUnless(os.environ.get("AIP_LIVE") == "1", "needs a cluster: set AIP_LIVE=1 and AIP_PROMPT_URL")
class LiveTest(unittest.TestCase):
    def test_a_sent_phrase_is_not_in_logs_or_metrics(self):
        phrase = f"{PHRASE} {uuid.uuid4().hex}"
        send(os.environ["AIP_PROMPT_URL"], os.environ["AIP_PROMPT_MODEL"], phrase, os.environ.get("AIP_PROMPT_TOKEN"))
        # Logs and scrapes lag behind the request.
        time.sleep(float(os.environ.get("AIP_PROMPT_WAIT", "60")))
        self.assertEqual(leaks(collect(kubectl), phrase), [])


if __name__ == "__main__":
    unittest.main()
