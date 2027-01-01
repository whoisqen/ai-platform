#!/usr/bin/env python3
"""Fallback, conversation affinity and cache salt, without a cluster (005 T020, T022, T023, T052, 006 T014)."""

import http.server
import json
import os
import threading
import unittest
import urllib.error
import urllib.request

import render as gateway

# Concurrent generations of 005 SC-004.
BURST = 115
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
        sections = {r["metadata"]["name"]: [rule["name"] for rule in r["spec"]["rules"]]
                    for r in gateway.kind(self.docs, "AIGatewayRoute")}
        targeted = []
        for doc in gateway.kind(self.docs, "BackendTrafficPolicy"):
            for ref in doc["spec"]["targetRefs"]:
                self.assertEqual((ref["group"], ref["kind"]), ("gateway.networking.k8s.io", "HTTPRoute"))
                self.assertIn(ref["sectionName"], sections[ref["name"]])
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


SHARED = ["developers", "product", "support", "sales", "marketing"]
CLOSED = ["hr", "accounting", "management"]


class CacheSaltTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.docs = gateway.render()

    def test_developer_routes_get_the_developers_salt(self):
        for model in ["code", "reasoning"]:
            for attempt in [0, 1]:
                _, body = gateway.upstream(self.docs, model, body={"cache_salt": "hr"}, attempt=attempt)
                self.assertEqual(body["cache_salt"], "developers", (model, attempt))

    def salt(self, model, groups, attempt=0, mode=None, docs=None):
        headers = {**gateway.department_headers(groups), **(mode or {})}
        _, body = gateway.upstream(docs or self.docs, model, headers, {"cache_salt": "developers"}, attempt=attempt)
        return body.get("cache_salt")

    def test_each_department_gets_its_own_salt_on_shared_models(self):
        for model, groups, attempts in [("general", SHARED, [0]), ("qwen-closed", CLOSED, [0, 1])]:
            for group in groups:
                for mode in [{}, {"x-reasoning": "on"}]:
                    for attempt in attempts:
                        self.assertEqual(self.salt(model, [group], attempt, mode), group, (model, group, mode, attempt))

    def test_a_role_without_a_department_has_a_separate_salt(self):
        self.assertEqual(self.salt("general", ["platform-admins"]), "no-department-general")

    def test_a_second_group_follows_the_department_order(self):
        self.assertEqual(self.salt("general", ["support", "developers"]), "developers")

    def test_no_request_to_a_model_goes_without_a_salt(self):
        for docs in [self.docs, gateway.render("--set", "semanticCache.enabled=true")]:
            for rule in gateway.rules(docs):
                for ref in rule["backendRefs"]:
                    paths = [field["path"] for field in ref["bodyMutation"]["set"]]
                    self.assertIn("cache_salt", paths, (rule.get("name"), ref["name"]))

    def test_a_marked_request_keeps_the_salt_of_its_department(self):
        docs = gateway.render("--set", "semanticCache.enabled=true")
        headers = {"x-semantic-cache": "eligible", "x-authz-tenant-id": "support"}
        for mode in [{}, {"x-reasoning": "on"}]:
            for attempt in range(1 if mode else 2):
                _, body = gateway.upstream(docs, "general", {**headers, "x-department": "support", **mode}, attempt=attempt)
                self.assertEqual(body["cache_salt"], "support", (mode, attempt))

    def test_every_route_fits_the_rule_limit_of_the_crd(self):
        for route in gateway.kind(self.docs, "AIGatewayRoute"):
            self.assertLessEqual(len(route["spec"]["rules"]), 15, route["metadata"]["name"])


def burst(url, model, count, token=None, timeout=600):
    """Sends count chat completions at the same moment and returns their statuses; 0 is no answer."""
    headers = {"Content-Type": "application/json", **({"Authorization": f"Bearer {token}"} if token else {})}
    body = json.dumps({"model": model, "max_tokens": 8, "messages": [{"role": "user", "content": "hi"}]}).encode()
    statuses = [0] * count
    start = threading.Barrier(count)

    def send(index):
        request = urllib.request.Request(f"{url.rstrip('/')}/v1/chat/completions", data=body, headers=headers)
        start.wait()
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                response.read()
                statuses[index] = response.status
        except urllib.error.HTTPError as error:
            statuses[index] = error.code
        except OSError:
            pass

    threads = [threading.Thread(target=send, args=(index,)) for index in range(count)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return statuses


class Stub(http.server.BaseHTTPRequestHandler):
    """Answers only once BURST requests are in flight, so a smaller burst times out."""

    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        try:
            self.server.gate.wait()
            status = 200
        except threading.BrokenBarrierError:
            status = 503
        self.send_response(status)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *args):
        pass


class BurstServer(http.server.ThreadingHTTPServer):
    request_queue_size = BURST


class LoadTest(unittest.TestCase):
    def test_no_traffic_policy_refuses_the_burst(self):
        for doc in gateway.kind(gateway.render(), "BackendTrafficPolicy"):
            breaker = doc["spec"].get("circuitBreaker")
            if breaker:
                self.assertGreaterEqual(breaker["maxConnections"] + breaker["maxPendingRequests"], BURST, doc["metadata"]["name"])

    def test_the_burst_is_sent_at_once_and_errors_are_reported(self):
        server = BurstServer(("127.0.0.1", 0), Stub)
        server.gate = threading.Barrier(BURST, timeout=10)
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        try:
            url = f"http://127.0.0.1:{server.server_port}"
            self.assertEqual(burst(url, "example", BURST), [200] * BURST)
            server.gate = threading.Barrier(BURST, timeout=1)
            self.assertEqual(burst(url, "example", 2), [503, 503])
        finally:
            server.shutdown()
            thread.join()
            server.server_close()

    # AIP_GATEWAY_URL is the base URL of a gateway or simulator; AIP_TOKEN is needed behind the token check.
    @unittest.skipUnless(os.environ.get("AIP_GATEWAY_URL"), "live: set AIP_GATEWAY_URL")
    def test_a_running_server_answers_the_burst_without_errors(self):
        model = os.environ.get("AIP_MODEL", "local-simulator")
        statuses = burst(os.environ["AIP_GATEWAY_URL"], model, BURST, os.environ.get("AIP_TOKEN"))
        self.assertEqual({s: statuses.count(s) for s in set(statuses)}, {200: BURST})


if __name__ == "__main__":
    unittest.main()
