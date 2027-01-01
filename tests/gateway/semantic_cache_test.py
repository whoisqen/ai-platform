#!/usr/bin/env python3
"""Access before cache, separation, exclusions, TTL, invalidation and the disabled default, without a cluster (005 T046)."""

import itertools
import unittest

import yaml

import render as gateway

REPO = gateway.REPO
SETTINGS = REPO / "apps" / "gateway" / "semantic-cache.yaml"
ON = ("--set", "semanticCache.enabled=true")
MARK = {"x-semantic-cache": "eligible"}
TENANT = "x-authz-tenant-id"
OWNER = "gateway.envoyproxy.io/owning-gateway-name"
DEPARTMENTS = ["developers", "marketing", "product", "sales", "support"]


def spec(docs, kind, name):
    (found,) = [d for d in gateway.kind(docs, kind) if d["metadata"]["name"] == name]
    return found.get("spec", found.get("data"))


def cache_of(docs, backend):
    """Follows a cache backend of the model gateway to the listener, route, processor and model behind it."""
    (endpoint,) = spec(docs, "Backend", backend)["endpoints"]
    assert endpoint["fqdn"]["hostname"] == "models-cache.envoy-gateway-system.svc.cluster.local", endpoint
    (listener,) = [l for l in spec(docs, "Gateway", "models-cache")["listeners"] if l["port"] == endpoint["fqdn"]["port"]]
    (route,) = [
        d for d in gateway.kind(docs, "HTTPRoute")
        if [(p["name"], p["sectionName"]) for p in d["spec"]["parentRefs"]] == [("models-cache", listener["name"])]
    ]
    (policy,) = [
        d["spec"] for d in gateway.kind(docs, "EnvoyExtensionPolicy")
        if [r["name"] for r in d["spec"]["targetRefs"]] == [route["metadata"]["name"]]
    ]
    (processor,) = policy["extProc"]
    (ref,) = processor["backendRefs"]
    (rule,) = route["spec"]["rules"]
    (model,) = rule["backendRefs"]
    return {"listener": listener["name"], "rule": rule, "processor": processor, "router": ref["name"], "model": model["name"]}


def caches_used(docs, headers, model="general"):
    """The cache backends a request may reach on any attempt."""
    rule = gateway.route(docs, {**headers, gateway.MODEL_HEADER: model})
    return [r["name"] for r in (rule or {}).get("backendRefs", []) if r["name"].startswith("semantic-cache-")]


def marked(department, **extra):
    return {TENANT: department, **MARK, **extra}


def router(docs, department="support"):
    return yaml.safe_load(spec(docs, "ConfigMap", f"semantic-cache-router-{department}")["config.yaml"])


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
        text = yaml.safe_dump_all(gateway.render())
        for word in ["semantic", "models-cache", TENANT]:
            self.assertNotIn(word, text)

    def test_never_rendered_without_the_token_check(self):
        text = yaml.safe_dump_all(gateway.render("-f", str(gateway.CHART / "values-local.yaml"), *ON))
        self.assertNotIn("semantic", text)
        self.assertNotIn("models-cache", text)

    def test_no_profile_enables_it(self):
        files = [*gateway.CHART.glob("values*.yaml"), *(REPO / "clusters").rglob("*.yaml")]
        for path in files:
            self.assertNotIn("semanticCache", path.read_text(), path)

    def test_enabling_in_the_file_requires_the_measurement_report(self):
        if yaml.safe_load(SETTINGS.read_text())["enabled"]:
            self.assertTrue((REPO / "docs" / "verification" / "semantic-cache.md").is_file())


class Enabled(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.docs = gateway.render(*ON)


class AccessBeforeCacheTest(Enabled):
    def test_the_model_gateway_runs_no_cache_processor(self):
        for policy in gateway.kind(self.docs, "EnvoyExtensionPolicy"):
            for ref in policy["spec"]["targetRefs"]:
                if ref == {"group": "gateway.networking.k8s.io", "kind": "Gateway", "name": "models"}:
                    self.assertNotIn("extProc", policy["spec"])
                    continue
                self.assertEqual(ref["kind"], "HTTPRoute")
                self.assertTrue(ref["name"].startswith("models-cache-"), ref)

    def test_a_cache_is_reached_only_with_the_group_of_that_department(self):
        for department, group, model in itertools.product(DEPARTMENTS, gateway.GROUPS, ["general", "code", "qwen-closed"]):
            headers = marked(department)
            reached = caches_used(self.docs, headers, model)
            if reached and gateway.allowed(self.docs, {**headers, gateway.MODEL_HEADER: model}, [group]):
                self.assertEqual((model, reached), ("general", [f"semantic-cache-{group}"]), (department, group, model))

    def test_the_department_itself_is_let_through(self):
        for department in DEPARTMENTS:
            headers = {**marked(department), gateway.MODEL_HEADER: "general"}
            self.assertTrue(gateway.allowed(self.docs, headers, [department]), department)

    def test_closed_departments_are_refused(self):
        for closed in ["hr", "accounting", "management"]:
            headers = {**marked("support"), gateway.MODEL_HEADER: "general"}
            self.assertFalse(gateway.allowed(self.docs, headers, [closed, "support"]), closed)

    def test_an_employee_of_two_departments(self):
        def may(department):
            return gateway.allowed(self.docs, {**marked(department), gateway.MODEL_HEADER: "general"}, ["support", "sales"])

        self.assertEqual([may("support"), may("sales"), may("marketing")], [True, True, False])

    def test_only_the_model_gateway_reaches_the_cache_gateway(self):
        policy = spec(self.docs, "NetworkPolicy", "envoy-models-cache")
        self.assertEqual(policy["podSelector"]["matchLabels"], {OWNER: "models-cache"})
        self.assertEqual(policy["policyTypes"], ["Ingress", "Egress"])
        (ingress,) = policy["ingress"]
        self.assertEqual(ingress["from"], [{"podSelector": {"matchLabels": {OWNER: "models"}}}])
        ports = [l["port"] for l in spec(self.docs, "Gateway", "models-cache")["listeners"]]
        self.assertEqual([p["port"] for p in ingress["ports"]], ports)
        service = spec(self.docs, "EnvoyProxy", "models-cache")["provider"]["kubernetes"]["envoyService"]
        self.assertEqual(service, {"name": "models-cache", "type": "ClusterIP"})

    def test_nothing_exposes_the_cache_gateway_outside(self):
        docs = gateway.render(*ON, "--set", "external.enabled=true")
        for route in gateway.kind(docs, "HTTPRoute"):
            for ref in route["spec"]["rules"][0].get("backendRefs", []):
                self.assertNotEqual(ref["name"], "models-cache", route["metadata"]["name"])

    def test_general_without_the_department_header_is_unchanged(self):
        before = gateway.render()
        headers = {gateway.MODEL_HEADER: "general"}
        for group in gateway.GROUPS:
            self.assertEqual(gateway.allowed(self.docs, headers, [group]), gateway.allowed(before, headers, [group]))


class SeparationTest(Enabled):
    def test_each_department_has_its_own_listener_and_router(self):
        chains = []
        for department in DEPARTMENTS:
            (backend,) = caches_used(self.docs, marked(department))
            chain = cache_of(self.docs, backend)
            self.assertEqual((chain["listener"], chain["router"]), (department, f"semantic-cache-router-{department}"))
            host = spec(self.docs, "Backend", chain["router"])["endpoints"][0]["fqdn"]["hostname"]
            self.assertEqual(host, f"semantic-cache-router-{department}.semantic-cache.svc.cluster.local")
            chains.append(chain)
        self.assertEqual(len({c["router"] for c in chains}), len(DEPARTMENTS))

    def test_the_cache_is_not_chosen_by_a_request_header(self):
        for route in gateway.kind(self.docs, "HTTPRoute"):
            if route["metadata"]["name"].startswith("models-cache-"):
                (rule,) = route["spec"]["rules"]
                self.assertEqual(rule["matches"], [{"path": {"type": "Exact", "value": "/v1/chat/completions"}}])

    def test_the_router_also_partitions_by_department(self):
        for department in DEPARTMENTS:
            self.assertEqual(plugin(router(self.docs, department))["scope"], "tenant")

    def test_client_identity_and_cache_controls_are_removed(self):
        removed = spec(self.docs, "ClientTrafficPolicy", "models-cache")["headers"]["earlyRequestHeaders"]["remove"]
        for header in ["x-authz-user-id", "x-authz-user-groups", "x-authz-team-id", "x-vsr-cache-control",
                       "x-vsr-skip-processing", "x-vllm-priority"]:
            self.assertIn(header, removed)
        self.assertNotIn(TENANT, removed)


class ExclusionTest(Enabled):
    def test_other_models_never_reach_a_cache(self):
        for model in ["code", "reasoning", "qwen-closed"]:
            for extra in [{}, {"x-reasoning": "on"}, {"x-reasoning-effort": "low"}]:
                self.assertEqual(caches_used(self.docs, marked("developers", **extra), model), [], (model, extra))

    def test_unknown_eligibility_bypasses(self):
        full = marked("support")
        for dropped in full:
            self.assertEqual(caches_used(self.docs, {k: v for k, v in full.items() if k != dropped}), [], dropped)
        for name, value in [(TENANT, "hr"), (TENANT, "support,sales"), ("x-semantic-cache", "yes")]:
            self.assertEqual(caches_used(self.docs, {**full, name: value}), [], (name, value))

    def test_a_reasoning_request_bypasses_and_keeps_thinking_on(self):
        headers = marked("support", **{"x-reasoning": "on"})
        self.assertEqual(caches_used(self.docs, headers), [])
        name, body = gateway.upstream(self.docs, "general", client_headers=headers)
        self.assertEqual((name, body["chat_template_kwargs"]), ("qwen-shared", {"enable_thinking": True}))

    def test_a_marked_request_is_rewritten_like_any_general_one(self):
        sent = {"cache_salt": "x", "priority": -100, "chat_template_kwargs": {"enable_thinking": True}}
        _, plain = gateway.upstream(self.docs, "general", client_headers=gateway.department_headers(["support"]), body=sent)
        _, cached = gateway.upstream(self.docs, "general", client_headers=marked("support"), body=sent)
        # The router knows the public name and rewrites it to the model server's one.
        self.assertEqual(cached, {**plain, "model": "general"})
        config = router(self.docs)
        self.assertEqual(config["entrypoints"][0]["model_names"], ["general"])
        self.assertEqual(decision(config)["modelRefs"], [{"model": "qwen-shared", "use_reasoning": False}])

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


class FailureTest(Enabled):
    def test_a_failing_router_stops_the_request_on_the_cache_gateway(self):
        (backend,) = caches_used(self.docs, marked("support"))
        self.assertIs(cache_of(self.docs, backend)["processor"]["failOpen"], False)

    def test_the_model_gateway_then_asks_the_model_directly(self):
        headers = marked("support")
        name, body = gateway.upstream(self.docs, "general", client_headers=headers, attempt=1)
        self.assertEqual((name, body["model"]), ("qwen-shared", "qwen-shared"))
        self.assertEqual(body["chat_template_kwargs"], {"enable_thinking": False})
        retry = spec(self.docs, "BackendTrafficPolicy", "models-semantic-cache")["retry"]
        self.assertEqual(retry["numAttemptsPerPriority"], 1)
        self.assertEqual(retry["retryOn"]["httpStatusCodes"], [500, 502, 503])
        self.assertNotIn("perRetry", retry)


class RenderTest(Enabled):
    def test_high_similarity_and_ttl(self):
        config = router(self.docs)
        self.assertEqual(plugin(config)["mode"], "exact_then_semantic")
        self.assertGreaterEqual(plugin(config)["semantic"]["match"]["recall"]["min_similarity"], 0.95)
        self.assertEqual(plugin(config)["ttl_seconds"], 3600)
        self.assertEqual(config["global"]["stores"]["response_cache"]["ttl_seconds"], 3600)

    def test_the_cache_gateway_takes_what_the_model_gateway_takes(self):
        outer, inner = (spec(self.docs, "ClientTrafficPolicy", n) for n in ["models", "models-cache"])
        self.assertEqual(inner["connection"], outer["connection"])
        self.assertEqual(inner["timeout"], outer["timeout"])

    def test_routes_stay_within_the_rule_limit(self):
        for route in gateway.kind(self.docs, "AIGatewayRoute"):
            self.assertLessEqual(len(route["spec"]["rules"]), 15, route["metadata"]["name"])

    def test_conversation_affinity_is_kept_to_the_model(self):
        for name in ["models-semantic-cache", "models-cache"]:
            balancer = spec(self.docs, "BackendTrafficPolicy", name)["loadBalancer"]
            self.assertEqual(balancer["consistentHash"]["headers"], [{"name": "x-conversation-id"}])

    def test_network_paths_of_the_two_gateways(self):
        def egress(name):
            rules = spec(self.docs, "NetworkPolicy", name)["egress"]
            return [(r["to"][0].get("namespaceSelector", r["to"][0].get("podSelector"))["matchLabels"],
                     r["to"][0].get("podSelector", {}).get("matchLabels"), [p["port"] for p in r["ports"]]) for r in rules]

        ports = [l["port"] for l in spec(self.docs, "Gateway", "models-cache")["listeners"]]
        self.assertIn(({OWNER: "models-cache"}, {OWNER: "models-cache"}, ports), egress("envoy-models"))
        routers = [pod for ns, pod, _ in egress("envoy-models-cache") if ns.get("kubernetes.io/metadata.name") == "semantic-cache"]
        self.assertEqual(sorted(p["app.kubernetes.io/instance"] for p in routers),
                         [f"semantic-cache-router-{d}" for d in DEPARTMENTS])
        self.assertNotIn("semantic-cache", str(egress("envoy-models")))


class InvalidationTest(unittest.TestCase):
    def test_a_new_index_revision_starts_every_cache_empty(self):
        def configurations(*options):
            docs = gateway.render(*ON, *options)
            return [plugin(router(docs, d)) for d in DEPARTMENTS]

        for first, second in zip(configurations(), configurations("--set-string", "semanticCache.indexRevision=rebuilt-2")):
            self.assertEqual(second.pop("revision"), {"cache_epoch": "rebuilt-2"})
            self.assertNotEqual(first.pop("revision"), {"cache_epoch": "rebuilt-2"})
            self.assertEqual(first, second)

    def test_an_empty_index_revision_is_refused(self):
        result = gateway.helm(*ON, "--set-string", "semanticCache.indexRevision=")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("indexRevision", result.stderr)


if __name__ == "__main__":
    unittest.main()
