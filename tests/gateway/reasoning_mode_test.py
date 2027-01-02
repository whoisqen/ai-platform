#!/usr/bin/env python3
"""Thinking mode and effort set by the gateway on every request, without a cluster (005 T041, T053)."""

import json
import subprocess
import unittest

import yaml

import render as gateway

EFFORT = "x-reasoning-effort"
REASONING = "x-reasoning"
# A client that tries to choose the mode itself.
FORGED = {"chat_template_kwargs": {"thinking": False, "reasoning_effort": "max"}, "reasoning_effort": "max",
          "chat_template": "x", "messages": []}


def policies(docs):
    """BackendTrafficPolicy spec by model name."""
    return {d["metadata"]["name"].removeprefix("models-"): d["spec"] for d in gateway.kind(docs, "BackendTrafficPolicy")}


class ReasoningModeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.docs = gateway.render()

    def kwargs(self, model, headers=None):
        _, body = gateway.upstream(self.docs, model, headers, FORGED)
        self.assertNotIn("reasoning_effort", body)
        self.assertNotIn("chat_template", body)
        self.assertEqual(body["messages"], [])
        return body["chat_template_kwargs"]

    def test_code_effort(self):
        cases = [(None, "high"), ("low", "low"), ("xhigh", "xhigh"), ("max", "high"), ("none", "high"), ("high", "high")]
        for asked, effort in cases:
            headers = {EFFORT: asked} if asked else {}
            self.assertEqual(self.kwargs("code", headers), {"thinking": True, "reasoning_effort": effort}, asked)

    def test_reasoning_is_always_max(self):
        for headers in [{}, {EFFORT: "low"}, {REASONING: "off"}]:
            self.assertEqual(self.kwargs("reasoning", headers), {"thinking": True, "reasoning_effort": "max"})

    def test_any_deepseek_replica_serves_both_modes(self):
        rules = [r for r in gateway.rules(self.docs) if r["matches"][0]["headers"][0]["value"] in ["code", "reasoning"]]
        # Every effort variant goes to the same backend, and none of them changes how a replica is picked.
        self.assertEqual({min(r["backendRefs"], key=lambda b: b.get("priority", 0))["name"] for r in rules}, {"deepseek"})
        balancers = {name: p["loadBalancer"] for name, p in policies(self.docs).items() if name in ["code", "reasoning"]}
        self.assertEqual(balancers["code"], balancers["reasoning"])
        hashed = {h["name"] for h in balancers["code"]["consistentHash"]["headers"]}
        self.assertFalse(hashed & {EFFORT, REASONING, gateway.MODEL_HEADER})
        result = subprocess.run(["helm", "template", "deepseek", str(gateway.REPO / "serving/chart"), "--namespace", "models",
                                 "-f", str(gateway.REPO / "serving/catalog/prod/deepseek.yaml")],
                                capture_output=True, encoding="utf-8", check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        server = [d for d in yaml.safe_load_all(result.stdout) if d]
        (deployment,) = gateway.kind(server, "Deployment")
        (service,) = gateway.kind(server, "Service")
        (backend,) = [d for d in gateway.kind(self.docs, "Backend") if d["metadata"]["name"] == "deepseek"]
        self.assertEqual(backend["spec"]["endpoints"][0]["fqdn"]["hostname"],
                         f'{service["metadata"]["name"]}.models.svc.cluster.local')
        self.assertEqual(service["spec"]["selector"], deployment["spec"]["selector"]["matchLabels"])
        # The server has no thinking default of its own: the mode comes with each request.
        (container,) = deployment["spec"]["template"]["spec"]["containers"]
        settings = [*container["args"], *(e["name"] for e in container["env"])]
        self.assertNotRegex(" ".join(settings).lower(), "thinking|reasoning.effort|chat.template")

    def test_general_thinks_only_on_request(self):
        for model in ["general", "qwen-closed"]:
            self.assertEqual(self.kwargs(model), {"enable_thinking": False}, model)
            self.assertEqual(self.kwargs(model, {REASONING: "on"}), {"enable_thinking": True}, model)
            self.assertEqual(self.kwargs(model, {EFFORT: "max"}), {"enable_thinking": False}, model)

    def test_every_department_rule_sets_the_mode(self):
        for rule in gateway.rules(self.docs):
            for ref in rule["backendRefs"]:
                paths = [f["path"] for f in ref["bodyMutation"]["set"]]
                self.assertEqual(paths.count("chat_template_kwargs"), 1)
                self.assertEqual(len(paths), len(set(paths)))

    def test_reasoning_length_is_limited_on_the_reasoning_route_only(self):
        forged = {"thinking_token_budget": -1}
        # The fallback caps output at 32000 tokens, so its budget is smaller than the one of DeepSeek.
        for attempt, budget in [(0, 32768), (1, 24576)]:
            _, body = gateway.upstream(self.docs, "reasoning", body=forged, attempt=attempt)
            self.assertEqual(body["thinking_token_budget"], budget)
        for model in ["code", "general", "qwen-closed"]:
            paths = [f["path"] for r in gateway.rules(self.docs) for ref in r["backendRefs"]
                     if r["matches"][0]["headers"][0]["value"] == model for f in ref["bodyMutation"]["set"]]
            self.assertNotIn("thinking_token_budget", paths, model)

    def test_deepseek_gets_only_values_the_pinned_server_renders(self):
        # vLLM 0.36.0 renders low as 50, high and xhigh as 75, max as 100 (research.md, T040).
        refs = [b for r in gateway.rules(self.docs) for b in r["backendRefs"] if b["name"] == "deepseek"]
        self.assertTrue(refs)
        for ref in refs:
            (value,) = [f["value"] for f in ref["bodyMutation"]["set"] if f["path"] == "chat_template_kwargs"]
            kwargs = json.loads(value)
            self.assertEqual(sorted(kwargs), ["reasoning_effort", "thinking"])
            self.assertIs(kwargs["thinking"], True)
            self.assertIn(kwargs["reasoning_effort"], ["low", "high", "xhigh", "max"])

    def test_qwen_gets_only_the_switch_its_encoder_declares(self):
        # vLLM 0.36.0 drops any other argument without an error (research.md, T050).
        refs = [b for r in gateway.rules(self.docs) for b in r["backendRefs"] if b["name"].startswith("qwen-")]
        self.assertTrue(refs)
        for ref in refs:
            (value,) = [f["value"] for f in ref["bodyMutation"]["set"] if f["path"] == "chat_template_kwargs"]
            self.assertIn(json.loads(value), [{"enable_thinking": True}, {"enable_thinking": False}], ref["name"])

    def test_every_server_gets_the_repeat_detection_of_its_catalog_entry(self):
        forged = {"repetition_detection": {"max_pattern_size": 0}}
        for model in ["code", "reasoning", "general", "qwen-closed"]:
            for attempt in range(2 if model in ["code", "reasoning"] else 1):
                backend, body = gateway.upstream(self.docs, model, body=forged, attempt=attempt)
                record = yaml.safe_load((gateway.REPO / "serving/catalog/prod" / f"{backend}.yaml").read_text())
                want = record["repetitionDetection"]
                self.assertEqual(body["repetition_detection"], {
                    "min_pattern_size": want["minPatternSize"], "max_pattern_size": want["maxPatternSize"],
                    "min_count": want["minCount"]}, (model, attempt))

    def test_a_backend_without_a_catalog_entry_is_rejected(self):
        result = gateway.helm("--set", "departments.backends.other.namespace=models",
                              "--set", "departments.models[0].backend=other")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("catalog", result.stderr)

    def test_concurrent_reasoning_waits_in_a_queue(self):
        limited = {name: p["circuitBreaker"] for name, p in policies(self.docs).items() if "circuitBreaker" in p}
        self.assertEqual(list(limited), ["reasoning"])
        # Connections limit concurrency on HTTP/1.1; maxParallelRequests would reject instead of queueing.
        self.assertEqual(limited["reasoning"], {"maxConnections": 16, "maxPendingRequests": 1024})

    def test_code_is_served_first_whatever_the_client_asks(self):
        for model in ["code", "reasoning", "general", "qwen-closed"]:
            for attempt in range(2 if model in ["code", "reasoning"] else 1):
                _, body = gateway.upstream(self.docs, model, body={"priority": -100}, attempt=attempt)
                self.assertEqual(body["priority"], 0 if model == "code" else 10, model)

    def test_client_cannot_set_the_priority_by_header(self):
        # vLLM prefers this header over the body field.
        (policy,) = gateway.kind(self.docs, "ClientTrafficPolicy")
        self.assertIn("x-vllm-priority", policy["spec"]["headers"]["earlyRequestHeaders"]["remove"])

    def test_a_forged_model_header_is_authorized_like_the_route(self):
        headers = {gateway.MODEL_HEADER: "code", EFFORT: "xhigh"}
        self.assertFalse(gateway.allowed(self.docs, headers, ["support"]))


if __name__ == "__main__":
    unittest.main()
