#!/usr/bin/env python3
"""Thinking mode and effort set by the gateway on every request, without a cluster (005 T041)."""

import unittest

import render as gateway

EFFORT = "x-reasoning-effort"
REASONING = "x-reasoning"
# A client that tries to choose the mode itself.
FORGED = {"chat_template_kwargs": {"thinking": False, "reasoning_effort": "max"}, "reasoning_effort": "max",
          "chat_template": "x", "messages": []}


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

    def test_general_thinks_only_on_request(self):
        for model in ["general", "qwen-closed"]:
            self.assertEqual(self.kwargs(model), {"enable_thinking": False}, model)
            self.assertEqual(self.kwargs(model, {REASONING: "on"}), {"enable_thinking": True}, model)
            self.assertEqual(self.kwargs(model, {EFFORT: "max"}), {"enable_thinking": False}, model)

    def test_every_department_rule_sets_the_mode(self):
        for rule in gateway.rules(self.docs):
            (ref,) = rule["backendRefs"]
            self.assertEqual([f["path"] for f in ref["bodyMutation"]["set"]], ["chat_template_kwargs"])

    def test_a_forged_model_header_is_authorized_like_the_route(self):
        headers = {gateway.MODEL_HEADER: "code", EFFORT: "xhigh"}
        self.assertFalse(gateway.allowed(self.docs, headers, ["support"]))


if __name__ == "__main__":
    unittest.main()
