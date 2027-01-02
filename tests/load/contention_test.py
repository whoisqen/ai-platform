#!/usr/bin/env python3
"""Runs contention.py against a local stub of the gateway and Prometheus; no platform and no k6 needed."""

import heapq
import http.server
import itertools
import json
import os
import pathlib
import subprocess
import sys
import threading
import time
import unittest
import urllib.parse

SCRIPT = pathlib.Path(__file__).with_name("contention.py")
GROUPS = ("developers", "support", "sales", "hr")
# the routes of apps/gateway/auth.yaml that the scenarios use
ALLOWED = {"code": {"developers"}, "reasoning": {"developers"},
           "general": {"developers", "support", "sales"}, "qwen-closed": {"hr"}}
SERVICE = 0.25


class Platform(http.server.ThreadingHTTPServer):
    """A gateway with a fixed number of slots; `fault` breaks one rule the scenarios must catch."""

    daemon_threads = True
    request_queue_size = 256

    def __init__(self, fault=None, slots=4, limit=None):
        super().__init__(("127.0.0.1", 0), Handler)
        self.fault, self.slots, self.limit = fault, slots, limit
        self.condition = threading.Condition()
        self.queue, self.order = [], itertools.count()
        self.running = {"code": 0, "reasoning": 0, "general": 0, "qwen-closed": 0}
        self.turns = {}
        self.deepseek_replicas = 1
        self.seen = []

    def free(self, model):
        if self.limit and model == "reasoning" and self.running["reasoning"] >= self.limit:
            return False
        return sum(self.running.values()) < self.slots

    def rank(self, model, group):
        number = next(self.order)
        if self.fault == "fifo":
            return (number,)
        if self.fault != "no-priority" and model in ("code", "reasoning"):
            return (0 if model == "code" else 10, number)
        # fair queue: the nth request of a department waits behind the nth request of every other one
        turn = self.turns[group] = self.turns.get(group, 0) + 1
        return (turn, number)

    def acquire(self, model, group):
        with self.condition:
            entry = (self.rank(model, group), model)
            heapq.heappush(self.queue, entry)
            while not (self.free(model) and entry == min(e for e in self.queue if self.free(e[1]))):
                self.condition.wait(1)
            self.queue.remove(entry)
            heapq.heapify(self.queue)
            self.running[model] += 1
            self.condition.notify_all()

    def release(self, model):
        with self.condition:
            self.running[model] -= 1
            self.condition.notify_all()


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, status, body, kind="application/json"):
        data = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        server = self.server
        query = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)["query"][0]
        with server.condition:
            if "waiting" in query:
                value = len(server.queue)
            elif "running" in query:
                value = server.running["reasoning"] + server.running["code"]
            else:
                value = server.deepseek_replicas
        result = [] if server.fault == "no-series" else [{"value": [0, str(value)]}]
        self.reply(200, json.dumps({"status": "success", "data": {"result": result}}))

    def do_POST(self):
        server = self.server
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        model = body["model"]
        group = self.headers.get("Authorization", "").removeprefix("Bearer token-")
        with server.condition:
            server.seen.append((model, group))
        if server.fault == "wakes" and group == "support":
            server.deepseek_replicas = 2
        if group not in ALLOWED[model] and not (server.fault == "leak" and model == "code"):
            self.reply(403, "{}")
            return
        if server.fault == "refuse" and model == "reasoning" and server.running["reasoning"] >= 4:
            self.reply(429, "{}")
            return
        server.acquire(model, group)
        try:
            if server.fault == "slow-token":
                time.sleep(1.7)
            time.sleep(8 * SERVICE if body["max_tokens"] > 1000 else SERVICE)
        finally:
            server.release(model)
        answered = "deepseek" if model in ("code", "reasoning") else model
        if server.fault == "deepseek-general" and model == "general":
            answered = "deepseek"
        delta = json.dumps({"model": answered, "choices": [{"delta": {"content": "ok"}}]})
        done = "" if server.fault == "cut" else "data: [DONE]\n\n"
        self.reply(200, f"data: {delta}\n\n{done}", "text/event-stream")


def run(scenario, fault=None, slots=4, limit=None, tokens=GROUPS, **env):
    server = Platform(fault, slots, limit)
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    url = f"http://127.0.0.1:{server.server_port}"
    settings = {"PATH": os.environ["PATH"], "BASE_URL": f"{url}/v1", "PROMETHEUS_URL": url,
                "SAMPLE_SECONDS": "0.05", "TIMEOUT": "60", "WAKE_SECONDS": "0",
                **{f"TOKEN_{group.upper()}": f"token-{group}" for group in tokens}, **env}
    settings = {key: value for key, value in settings.items() if value is not None}
    try:
        result = subprocess.run([sys.executable, "-B", str(SCRIPT), scenario], env=settings,
                                capture_output=True, encoding="utf-8", timeout=120, check=False)
    finally:
        server.shutdown()
        thread.join()
        server.server_close()
    return result, server


class Case(unittest.TestCase):
    def passed(self, result):
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("token-", result.stdout + result.stderr)

    def failed(self, result, word="FAIL"):
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(word, result.stdout, result.stderr)


class FairnessTest(Case):
    def test_one_request_does_not_wait_for_the_burst_of_another_department(self):
        result, server = run("fairness", BURST="40")
        self.passed(result)
        self.assertEqual([group for _, group in server.seen].count("support"), 40)
        self.assertEqual([group for _, group in server.seen].count("sales"), 1)

    def test_a_fifo_queue_fails(self):
        self.failed(run("fairness", "fifo", BURST="40")[0])

    def test_a_burst_that_forms_no_queue_proves_nothing(self):
        self.failed(run("fairness", slots=100, BURST="40")[0], "NOT VERIFIED")

    def test_without_two_departments_nothing_is_sent(self):
        result, server = run("fairness", tokens=("support",))
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(server.seen, [])


class ReasoningTest(Case):
    SETTINGS = {"REASONING": "24", "LIMIT": "8", "MAX_TOKENS": "500"}

    def test_requests_over_the_limit_wait(self):
        result, server = run("reasoning", slots=100, limit=8, **self.SETTINGS)
        self.passed(result)
        self.assertEqual(server.seen, [("reasoning", "developers")] * 24)

    def test_an_ignored_limit_fails(self):
        self.failed(run("reasoning", slots=100, **self.SETTINGS)[0])

    def test_a_refusal_instead_of_a_queue_fails(self):
        self.failed(run("reasoning", "refuse", slots=100, limit=8, **self.SETTINGS)[0])

    def test_no_metric_proves_nothing(self):
        self.failed(run("reasoning", "no-series", slots=100, limit=8, **self.SETTINGS)[0], "NOT VERIFIED")


class PriorityTest(Case):
    SETTINGS = {"SLOTS": "8", "PROBES": "8"}

    def test_waiting_code_requests_are_served_first(self):
        self.passed(run("priority", slots=8, **self.SETTINGS)[0])

    def test_arrival_order_fails(self):
        self.failed(run("priority", "no-priority", slots=8, **self.SETTINGS)[0])

    def test_free_slots_prove_nothing(self):
        self.failed(run("priority", slots=100, **self.SETTINGS)[0], "NOT VERIFIED")


class IsolationTest(Case):
    SETTINGS = {"REQUESTS": "4"}

    def test_only_developers_reach_the_coding_model(self):
        result, server = run("isolation", slots=100, **self.SETTINGS)
        self.passed(result)
        for group in ("support", "sales", "hr"):
            self.assertIn(("code", group), server.seen)
            self.assertIn(("reasoning", group), server.seen)
        self.assertIn(("code", "developers"), server.seen)

    def test_a_leaking_route_fails(self):
        self.failed(run("isolation", "leak", slots=100, **self.SETTINGS)[0])

    def test_the_coding_model_answering_another_route_fails(self):
        self.failed(run("isolation", "deepseek-general", slots=100, **self.SETTINGS)[0])

    def test_refused_requests_that_wake_the_coding_model_fail(self):
        self.failed(run("isolation", "wakes", slots=100, **self.SETTINGS)[0])

    def test_a_gateway_without_token_check_is_not_accepted(self):
        result, server = run("isolation", tokens=(), slots=100)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(server.seen, [])


class FirstTokenTest(Case):
    SETTINGS = {"SAMPLES": "5", "INTERVAL": "0"}

    def test_quick_first_tokens_pass(self):
        self.passed(run("first-token", slots=100, **self.SETTINGS)[0])

    def test_a_late_first_token_fails(self):
        self.failed(run("first-token", "slow-token", slots=100, **self.SETTINGS)[0])

    def test_a_truncated_answer_fails(self):
        self.failed(run("first-token", "cut", slots=100, **self.SETTINGS)[0])


if __name__ == "__main__":
    unittest.main()
