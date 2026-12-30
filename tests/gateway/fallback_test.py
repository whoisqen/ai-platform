#!/usr/bin/env python3
"""Fallback, conversation affinity and cache salt, without a cluster (005 T020, T022, T023, T052, 006 T014)."""

import unittest

import render as gateway

MODELS = ["code", "reasoning", "general", "qwen-closed"]
# a route with a second backend and the only groups that may use it
MOVES = {"code": ["developers"], "reasoning": ["developers"], "qwen-closed": ["hr", "accounting", "management"]}


def model_of(rule):
    return rule["matches"][0]["headers"][0]["value"]


def policy(docs, model):
    (found,) = [d["spec"] for d in gateway.kind(docs, "BackendTrafficPolicy") if d["metadata"]["name"] == f"models-{model}"]
    return found


class FallbackTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.docs = gateway.render()

    def test_only_deepseek_and_closed_routes_fall_back_to_shared(self):
        for rule in gateway.rules(self.docs):
            refs = [(ref["name"], ref.get("priority", 0)) for ref in rule["backendRefs"]]
            if model_of(rule) in ["code", "reasoning"]:
                self.assertEqual(refs, [("deepseek", 0), ("qwen-shared", 1)], model_of(rule))
            elif model_of(rule) == "qwen-closed":
                self.assertEqual(refs, [("qwen-closed", 0), ("qwen-shared", 1)])
            else:
                self.assertEqual(len(refs), 1, model_of(rule))
                self.assertNotEqual(refs[0][0], "deepseek", model_of(rule))

    def test_a_fallback_admits_no_other_group(self):
        for rule in gateway.rules(self.docs):
            if len(rule["backendRefs"]) == 1:
                continue
            headers = {h["name"]: h["value"] for h in rule["matches"][0]["headers"]}
            for group in gateway.GROUPS:
                self.assertEqual(gateway.allowed(self.docs, headers, [group]), group in MOVES[model_of(rule)], (headers, group))

    def test_qwen_answers_with_thinking_on_and_its_own_name(self):
        for model in ["code", "reasoning"]:
            name, body = gateway.upstream(self.docs, model, body={"chat_template_kwargs": {"thinking": False}}, attempt=1)
            self.assertEqual((name, body["model"]), ("qwen-shared", "qwen-shared"))
            self.assertEqual(body["chat_template_kwargs"], {"enable_thinking": True})

    def test_retry_moves_to_the_fallback_without_repeating_a_generation(self):
        for model in MOVES:
            spec = policy(self.docs, model)
            self.assertEqual(spec["retry"]["numAttemptsPerPriority"], 1)
            on = spec["retry"]["retryOn"]
            self.assertEqual(on["httpStatusCodes"], [502, 503])
            self.assertEqual(on["triggers"], ["connect-failure", "refused-stream", "retriable-status-codes"])
            self.assertNotIn("perRetry", spec["retry"])
            self.assertEqual(spec["timeout"]["tcp"]["connectTimeout"], "1s")
            self.assertIn("passive", spec["healthCheck"])
        self.assertNotIn("retry", policy(self.docs, "general"))


class PolicyTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.docs = gateway.render()

    def test_each_rule_has_exactly_one_policy(self):
        names = {r["name"]: model_of(r) for r in gateway.rules(self.docs)}
        self.assertEqual(len(names), len(gateway.rules(self.docs)))
        targeted = []
        for doc in gateway.kind(self.docs, "BackendTrafficPolicy"):
            for ref in doc["spec"]["targetRefs"]:
                self.assertEqual((ref["group"], ref["kind"], ref["name"]), ("gateway.networking.k8s.io", "HTTPRoute", "models"))
                self.assertEqual(doc["metadata"]["name"], "models-" + names[ref["sectionName"]])
                targeted.append(ref["sectionName"])
        self.assertEqual(sorted(targeted), sorted(names))

    def test_conversation_is_hashed_to_a_replica(self):
        for model in MODELS:
            self.assertEqual(policy(self.docs, model)["loadBalancer"], {
                "type": "ConsistentHash",
                "consistentHash": {"type": "Headers", "headers": [{"name": "x-conversation-id"}]},
            })

    def test_local_render_has_no_traffic_policy(self):
        docs = gateway.local()
        self.assertFalse(gateway.kind(docs, "BackendTrafficPolicy"))
        for rule in gateway.rules(docs):
            self.assertEqual(len(rule["backendRefs"]), 1)


class CacheSaltTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.docs = gateway.render()

    def test_developer_routes_get_the_developers_salt(self):
        for model in ["code", "reasoning"]:
            for attempt in [0, 1]:
                _, body = gateway.upstream(self.docs, model, body={"cache_salt": "hr"}, attempt=attempt)
                self.assertEqual(body["cache_salt"], "developers", (model, attempt))

    def test_a_client_cannot_borrow_a_salt_on_shared_routes(self):
        for model in ["general", "qwen-closed"]:
            _, body = gateway.upstream(self.docs, model, body={"cache_salt": "developers"})
            self.assertNotIn("cache_salt", body, model)


if __name__ == "__main__":
    unittest.main()
