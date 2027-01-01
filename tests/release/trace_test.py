#!/usr/bin/env python3
"""Checks that a gateway trace keeps the model, prompt and index versions and no message text (008 US4)."""

import json
import pathlib
import shutil
import subprocess
import unittest

import yaml

REPO = pathlib.Path(__file__).resolve().parents[2]
GATEWAY = REPO / "apps" / "gateway"
CHART = GATEWAY / "chart"
ROUTER_VALUES = REPO / "platform" / "network" / "agent-router" / "values.yaml"
PROMPT = "langfuse.trace.metadata.prompt_version"
INDEX = "langfuse.trace.metadata.index_version"


def load(path):
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def settings():
    return load(GATEWAY / "tracing.yaml")["tracing"]


def mapping():
    controller = load(ROUTER_VALUES)["ai-gateway-helm"]["controller"]
    return dict(pair.split(":") for pair in controller["spanRequestHeaderAttributes"].split(","))


class TraceSettingsTest(unittest.TestCase):
    def env(self):
        return {item["name"]: item for item in settings()["env"]}

    def test_prompt_and_index_versions_come_from_request_headers(self):
        self.assertEqual(mapping().get("x-prompt-version"), PROMPT)
        self.assertEqual(mapping().get("x-index-version"), INDEX)

    def test_rating_can_find_the_record_by_conversation(self):
        self.assertEqual(mapping().get("x-conversation-id"), "session.id")

    def test_model_version_and_no_message_text(self):
        # The gen_ai convention records the answering model and keeps message content opt-in.
        self.assertEqual(self.env()["AI_GATEWAY_TRACING_SEMCONV"]["value"], "gen_ai")
        self.assertEqual(self.env()["OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT"]["value"], "false")

    def test_traces_stay_in_the_cluster_and_the_key_comes_from_a_secret(self):
        endpoint = self.env()["OTEL_EXPORTER_OTLP_TRACES_ENDPOINT"]["value"]
        self.assertRegex(endpoint, r"^http://[a-z0-9-]+\.langfuse\.svc\.cluster\.local:3000/")
        headers = self.env()["OTEL_EXPORTER_OTLP_TRACES_HEADERS"]
        self.assertNotIn("value", headers)
        self.assertEqual(set(headers["valueFrom"]["secretKeyRef"]), {"name", "key"})

    def test_tracing_is_off_until_langfuse_exists(self):
        # Enabling also needs Langfuse (004 T009) and the checks listed in apps/gateway/README.md.
        self.assertFalse(settings()["enabled"])


@unittest.skipUnless(shutil.which("helm"), "helm is not installed: the chart render is not checked")
class TraceRenderTest(unittest.TestCase):
    def render(self, enabled):
        args = ["helm", "template", "gateway", str(CHART), "-n", "envoy-gateway-system",
                "-f", str(GATEWAY / "routes.yaml"), "-f", str(GATEWAY / "tracing.yaml"), "--set", f"tracing.enabled={enabled}"]
        out = subprocess.run(args, capture_output=True, encoding="utf-8", check=True).stdout
        return [doc for doc in yaml.safe_load_all(out) if doc]

    def env_of(self, docs):
        (config,) = [d for d in docs if d["kind"] == "GatewayConfig"]
        return config["spec"]["extProc"]["kubernetes"].get("env")

    def egress(self, docs):
        return [d for d in docs if d["kind"] == "NetworkPolicy" and d["metadata"]["name"] == "envoy-models-tracing"]

    def test_disabled_changes_nothing(self):
        docs = self.render("false")
        self.assertIsNone(self.env_of(docs))
        self.assertEqual(self.egress(docs), [])

    def test_a_values_override_of_the_switch_keeps_the_settings_file(self):
        # The cluster applications render without -f tracing.yaml, so a partial override must not drop env.
        args = ["helm", "template", "gateway", str(CHART), "-n", "envoy-gateway-system",
                "-f", str(GATEWAY / "routes.yaml"), "--set", "tracing.enabled=true"]
        out = subprocess.run(args, capture_output=True, encoding="utf-8", check=True).stdout
        docs = [doc for doc in yaml.safe_load_all(out) if doc]
        self.assertEqual(self.env_of(docs), settings()["env"])
        self.assertEqual(len(self.egress(docs)), 1)

    def test_an_override_cannot_turn_message_capture_on(self):
        # Without the semantic convention the router falls back to openinference, which records message text.
        env = settings()["env"]
        semconv, capture = "AI_GATEWAY_TRACING_SEMCONV", "OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT"
        cases = {
            "no semconv": [e for e in env if e["name"] != semconv],
            "no capture switch": [e for e in env if e["name"] != capture],
            "capture on": [{**e, "value": "true"} if e["name"] == capture else e for e in env],
            "later duplicate": env + [{"name": semconv, "value": "openinference"}],
        }
        for label, override in cases.items():
            with self.subTest(label):
                args = ["helm", "template", "gateway", str(CHART), "-n", "envoy-gateway-system",
                        "-f", str(GATEWAY / "routes.yaml"), "--set-json", "tracing=" + json.dumps({"enabled": True, "env": override})]
                out = subprocess.run(args, capture_output=True, encoding="utf-8")
                self.assertNotEqual(out.returncode, 0)
                self.assertIn("message content", out.stderr)

    def test_enabled_sets_the_exporter_and_opens_langfuse_only(self):
        docs = self.render("true")
        self.assertEqual(self.env_of(docs), settings()["env"])
        (policy,) = self.egress(docs)
        (rule,) = policy["spec"]["egress"]
        self.assertEqual(rule["to"][0]["namespaceSelector"]["matchLabels"], {"kubernetes.io/metadata.name": "langfuse"})
        self.assertEqual(rule["ports"], [{"protocol": "TCP", "port": 3000}])


if __name__ == "__main__":
    unittest.main()
