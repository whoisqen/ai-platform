#!/usr/bin/env python3
"""Exclusions, separation, TTL, invalidation and the disabled default of the semantic cache, without a cluster (005 T046)."""

import itertools
import unittest

import yaml

import render as gateway

REPO = gateway.REPO
SETTINGS = REPO / "apps" / "gateway" / "semantic-cache.yaml"
FILE_LIMITS = REPO / "apps" / "gateway" / "file-limits" / "values.yaml"
ON = ("--set", "semanticCache.enabled=true")
CACHE_ROUTE = "models-semantic-cache"
MARK = {"x-semantic-cache": "eligible"}
TENANT = "x-authz-tenant-id"
DEPARTMENTS = ["developers", "marketing", "product", "sales", "support"]


def names(docs):
    return sorted(f"{d['kind']}/{d['metadata']['name']}" for d in docs)


def matched(docs, headers):
    """Returns the route and rule that the gateway picks: most matching headers win, across routes."""
    rule = gateway.route(docs, headers)
    for route in gateway.kind(docs, "AIGatewayRoute"):
        if rule in route["spec"]["rules"]:
            return route["metadata"]["name"], rule
    return None, None


def extension(docs):
    (policy,) = [d["spec"] for d in gateway.kind(docs, "EnvoyExtensionPolicy") if d["metadata"]["name"] == "semantic-cache"]
    return policy


def reaches_cache(docs, headers):
    route, rule = matched(docs, headers)
    targets = {(r["name"], r.get("sectionName")) for r in extension(docs)["targetRefs"]}
    return rule is not None and (route, rule.get("name")) in targets


def router(docs):
    (found,) = [d for d in gateway.kind(docs, "ConfigMap") if d["metadata"]["name"] == "semantic-cache-router"]
    return yaml.safe_load(found["data"]["config.yaml"])


def decision(config):
    (recipe,) = config["recipes"]
    (found,) = recipe["decisions"]
    return found


def plugin(config):
    (found,) = decision(config)["plugins"]
    assert found["type"] == "response_cache", found["type"]
    return found["configuration"]


def decision_matches(config, request):
    """Models the conversation signals and the AND/NOT rule tree of the router."""
    signals = {s["name"]: s["feature"] for s in config["recipes"][0]["signals"]["conversation"]}

    def signal(name):
        source = signals[name]["source"]
        if source["type"] == "tool_definition":
            return bool(request.get("tools"))
        if source["type"] == "assistant_tool_call":
            return any(m.get("tool_calls") for m in request.get("messages", []))
        assert source["type"] == "message", source["type"]
        return any(m["role"] == source["role"] for m in request.get("messages", []))

    def node(rule):
        if "name" in rule:
            assert rule["type"] == "conversation"
            return signal(rule["name"])
        values = [node(child) for child in rule["conditions"]]
        if rule["operator"] == "NOT":
            assert len(values) == 1
            return not values[0]
        assert rule["operator"] == "AND"
        return all(values)

    return node(decision(config)["rules"])


class DisabledTest(unittest.TestCase):
    def test_disabled_in_the_settings_file(self):
        self.assertIs(yaml.safe_load(SETTINGS.read_text())["enabled"], False)

    def test_nothing_is_rendered_by_default(self):
        docs = gateway.render()
        self.assertEqual([d["metadata"]["name"] for d in gateway.kind(docs, "AIGatewayRoute")], ["models"])
        self.assertNotIn("semantic", yaml.safe_dump_all(docs))
        self.assertNotIn(TENANT, yaml.safe_dump_all(docs))

    def test_never_rendered_without_the_token_check(self):
        docs = gateway.render("-f", str(gateway.CHART / "values-local.yaml"), *ON)
        self.assertNotIn("semantic", yaml.safe_dump_all(docs))

    def test_no_profile_enables_it(self):
        files = [*gateway.CHART.glob("values*.yaml"), *(REPO / "clusters").rglob("*.yaml")]
        for path in files:
            self.assertNotIn("semanticCache", path.read_text(), path)

    def test_enabling_in_the_file_requires_the_measurement_report(self):
        if yaml.safe_load(SETTINGS.read_text())["enabled"]:
            self.assertTrue((REPO / "docs" / "verification" / "semantic-cache.md").is_file())


class ExclusionTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.docs = gateway.render(*ON)

    def headers(self, model, department="support", **extra):
        return {gateway.MODEL_HEADER: model, TENANT: department, **MARK, **extra}

    def test_an_eligible_general_question_reaches_the_cache(self):
        for department in DEPARTMENTS:
            self.assertTrue(reaches_cache(self.docs, self.headers("general", department)), department)

    def test_other_models_never_reach_the_cache(self):
        for model in ["code", "reasoning", "qwen-closed"]:
            for extra in [{}, {"x-reasoning": "on"}, {"x-reasoning-effort": "low"}]:
                self.assertFalse(reaches_cache(self.docs, self.headers(model, **extra)), (model, extra))

    def test_unknown_eligibility_bypasses(self):
        full = self.headers("general")
        for dropped in [TENANT, *MARK]:
            self.assertFalse(reaches_cache(self.docs, {k: v for k, v in full.items() if k != dropped}), dropped)
        for name, value in [(TENANT, "hr"), (TENANT, "support,sales"), ("x-semantic-cache", "yes")]:
            self.assertFalse(reaches_cache(self.docs, {**full, name: value}), (name, value))

    def test_a_reasoning_request_bypasses_and_keeps_thinking_on(self):
        headers = self.headers("general", **{"x-reasoning": "on"})
        self.assertFalse(reaches_cache(self.docs, headers))
        _, body = gateway.upstream(self.docs, "general", client_headers=headers)
        self.assertEqual(body["chat_template_kwargs"], {"enable_thinking": True})

    def test_a_marked_request_is_rewritten_like_any_general_one(self):
        sent = {"cache_salt": "x", "priority": -100, "chat_template_kwargs": {"enable_thinking": True}}
        plain = gateway.upstream(self.docs, "general", body=sent)
        self.assertEqual(gateway.upstream(self.docs, "general", client_headers=self.headers("general"), body=sent), plain)

    def test_agent_tool_traffic_bypasses(self):
        config = router(self.docs)
        question = {"role": "user", "content": "q"}
        self.assertTrue(decision_matches(config, {"messages": [question]}))
        for request in [
            {"messages": [question], "tools": [{"type": "function"}]},
            {"messages": [question, {"role": "assistant", "tool_calls": [{"id": "1"}]}, question]},
            {"messages": [question, {"role": "tool", "content": "r"}]},
        ]:
            self.assertFalse(decision_matches(config, request), request)

    def test_only_the_decision_turns_the_cache_on(self):
        config = router(self.docs)
        self.assertNotIn("plugins", config.get("global", {}))
        self.assertNotIn("request_controls", plugin(config))
        self.assertNotIn("personalized", plugin(config))

    def test_a_failing_router_means_no_cache(self):
        (processor,) = extension(self.docs)["extProc"]
        self.assertIs(processor["failOpen"], True)


class SeparationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.docs = gateway.render(*ON)

    def allowed(self, department, groups):
        return gateway.allowed(self.docs, {gateway.MODEL_HEADER: "general", TENANT: department, **MARK}, groups)

    def test_a_department_header_needs_that_group_in_the_token(self):
        for department, group in itertools.product(DEPARTMENTS, gateway.GROUPS):
            self.assertEqual(self.allowed(department, [group]), department == group, (department, group))

    def test_closed_departments_are_refused(self):
        for closed in ["hr", "accounting", "management"]:
            self.assertFalse(self.allowed("support", [closed, "support"]), closed)

    def test_two_departments_of_one_employee(self):
        for department in ["support", "sales"]:
            self.assertTrue(self.allowed(department, ["support", "sales"]))
        self.assertFalse(self.allowed("marketing", ["support", "sales"]))

    def test_general_without_the_header_is_unchanged(self):
        before = gateway.render()
        headers = {gateway.MODEL_HEADER: "general"}
        for group in gateway.GROUPS:
            self.assertEqual(gateway.allowed(self.docs, headers, [group]), gateway.allowed(before, headers, [group]))

    def test_the_router_partitions_by_that_header(self):
        self.assertEqual(plugin(router(self.docs))["scope"], "tenant")


class RenderTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.docs = gateway.render(*ON)

    def test_high_similarity_and_ttl(self):
        config = router(self.docs)
        self.assertEqual(plugin(config)["mode"], "exact_then_semantic")
        self.assertGreaterEqual(plugin(config)["semantic"]["match"]["recall"]["min_similarity"], 0.95)
        self.assertEqual(plugin(config)["ttl_seconds"], 3600)
        self.assertEqual(config["global"]["stores"]["response_cache"]["ttl_seconds"], 3600)

    def test_routes_stay_within_the_rule_limit(self):
        for route in gateway.kind(self.docs, "AIGatewayRoute"):
            self.assertLessEqual(len(route["spec"]["rules"]), 15, route["metadata"]["name"])

    def test_cache_route_keeps_conversation_affinity(self):
        (policy,) = [d["spec"] for d in gateway.kind(self.docs, "BackendTrafficPolicy") if d["metadata"]["name"] == CACHE_ROUTE]
        self.assertEqual([r["name"] for r in policy["targetRefs"]], [CACHE_ROUTE])
        self.assertEqual(policy["loadBalancer"]["consistentHash"]["headers"], [{"name": "x-conversation-id"}])

    def test_the_gateway_may_reach_the_router(self):
        (network,) = gateway.kind(self.docs, "NetworkPolicy")
        ports = [(e["to"][0].get("namespaceSelector", {}), e["ports"][0]["port"]) for e in network["spec"]["egress"]]
        self.assertIn(({"matchLabels": {"kubernetes.io/metadata.name": "semantic-cache"}}, 50051), ports)

    def test_file_limits_still_apply_to_the_cache_route(self):
        docs = gateway.render(*ON, "-f", str(FILE_LIMITS))
        limits = yaml.safe_load(FILE_LIMITS.read_text())["fileLimits"]["lua"]
        (lua,) = extension(docs)["lua"]
        self.assertEqual(lua["inline"].strip(), limits.strip())


class InvalidationTest(unittest.TestCase):
    def test_a_new_index_revision_starts_an_empty_cache(self):
        def configuration(*options):
            return plugin(router(gateway.render(*ON, *options)))

        first, second = configuration(), configuration("--set-string", "semanticCache.indexRevision=rebuilt-2")
        self.assertEqual(second.pop("revision"), {"cache_epoch": "rebuilt-2"})
        self.assertNotEqual(first.pop("revision"), {"cache_epoch": "rebuilt-2"})
        self.assertEqual(first, second)

    def test_an_empty_index_revision_is_refused(self):
        result = gateway.helm(*ON, "--set-string", "semanticCache.indexRevision=")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("indexRevision", result.stderr)


if __name__ == "__main__":
    unittest.main()
