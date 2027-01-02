#!/usr/bin/env python3
"""Runs scale_test.js (006 T011) with short stages against a local stub of the gateway and Prometheus; needs k6."""

import collections
import http.server
import json
import math
import os
import pathlib
import re
import subprocess
import threading
import time
import unittest
import urllib.parse

SCRIPT = pathlib.Path(__file__).with_name("scale_test.js")


class Platform(http.server.ThreadingHTTPServer):
    daemon_threads = True

    request_queue_size = 256

    def __init__(self, fault, floor=0, busy=7):
        super().__init__(("127.0.0.1", 0), Handler)
        self.fault = fault
        # minimum replicas of the schedule and running requests per replica that add the next one
        self.floor, self.busy = floor, busy
        self.lock = threading.Lock()
        self.active = 0
        self.seen = collections.deque()
        self.served = []
        self.woken = set()

    def load(self):
        """The highest number of requests in flight during the last second."""
        now = time.monotonic()
        while self.seen and now - self.seen[0][0] > 1:
            self.seen.popleft()
        return max([self.active, *(count for _, count in self.seen)])

    def replicas(self, deployment):
        if deployment != "deepseek":
            return 1 if deployment in self.woken else 0
        if self.fault == "over":
            return 5
        wanted = max(self.floor, min(4, math.ceil(self.load() / self.busy)))
        if self.fault == "early" and self.load():
            wanted = 2
        return min(wanted, 1) if self.fault == "stuck" else wanted


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, status, body):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        query = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)["query"][0]
        deployment = re.search(r'deployment="([^"]+)"', query).group(1)
        with self.server.lock:
            value = self.server.replicas(deployment)
        self.reply(200, {"status": "success", "data": {"resultType": "vector", "result": [{"value": [0, str(value)]}]}})

    def do_POST(self):
        server = self.server
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        model = body["model"]
        with server.lock:
            server.active += 1
            server.seen.append((time.monotonic(), server.active))
            number = len(server.served)
            own = "deepseek" if model == "code" else model
            answered = "deepseek" if model == "code" and server.replicas("deepseek") else "qwen-shared"
            server.served.append((model, self.headers.get("Authorization")))
            if server.fault == "wakes-closed":
                server.woken.add(own)
        long = body["max_tokens"] >= 10000
        time.sleep(6 if long else server.short)
        with server.lock:
            server.active -= 1
        if server.fault == "drop" and number == 5:
            self.reply(500, {})
            return
        finish = None if server.fault == "cut" or (long and server.fault == "cut-long") else "stop"
        self.reply(200, {"model": answered, "choices": [{"finish_reason": finish}]})


def run(scenario, fault=None, floor=0, busy=7, short=0.2, **env):
    server = Platform(fault, floor, busy)
    server.short = short
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    url = f"http://127.0.0.1:{server.server_port}"
    settings = {"SCENARIO": scenario, "BASE_URL": url, "PROMETHEUS_URL": url, "STAGE_SECONDS": "4",
                "IDLE_SECONDS": "4", "WAIT_SECONDS": "5", "K6_NO_USAGE_REPORT": "true", "no_proxy": "127.0.0.1",
                "NO_PROXY": "127.0.0.1", **env}
    try:
        result = subprocess.run(["k6", "run", "--quiet", str(SCRIPT)], env={**os.environ, **settings},
                                capture_output=True, encoding="utf-8", timeout=120, check=False)
    finally:
        server.shutdown()
        thread.join()
        server.server_close()
    return result, server.served


class CycleTest(unittest.TestCase):
    def test_zero_to_four_replicas_and_back_passes(self):
        result, served = run("cycle", TOKEN_DEVELOPER="developer-token")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertGreater(len(served), 100)
        self.assertEqual(set(served), {("code", "Bearer developer-token")})
        self.assertNotIn("developer-token", result.stdout + result.stderr)

    def test_faults_fail_the_run(self):
        for fault in ("drop", "cut", "stuck", "over"):
            with self.subTest(fault):
                result, _ = run("cycle", fault)
                self.assertNotEqual(result.returncode, 0, result.stdout)


class NightTest(unittest.TestCase):
    def test_closed_pools_stay_off_and_deepseek_starts(self):
        result, served = run("night", TOKEN_DEVELOPER="developer-token", TOKEN_HR="hr-token")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(served, [("qwen-closed", "Bearer hr-token"), ("qwen-code", "Bearer developer-token"),
                                  ("code", "Bearer developer-token")])

    def test_a_pool_that_starts_at_night_fails_the_run(self):
        result, _ = run("night", "wakes-closed")
        self.assertNotEqual(result.returncode, 0, result.stdout)


class SlotsTest(unittest.TestCase):
    def test_load_steps_follow_the_slots_of_a_replica(self):
        result, _ = run("cycle", busy=14, SLOTS="20")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


class ThresholdTest(unittest.TestCase):
    def test_the_second_replica_comes_only_above_the_busy_share(self):
        result, _ = run("threshold", floor=1)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_a_replica_added_too_early_or_never_fails(self):
        for fault in ("early", "stuck", "drop"):
            with self.subTest(fault):
                result, _ = run("threshold", fault, floor=1)
                self.assertNotEqual(result.returncode, 0, result.stdout)


class LimitTest(unittest.TestCase):
    def test_every_request_of_the_burst_is_answered_with_four_replicas(self):
        result, served = run("limit", floor=2, short=1, REQUESTS="60")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(len(served), 60)

    def test_a_fifth_replica_a_lost_request_or_an_unreached_limit_fails(self):
        for fault in ("over", "drop", "stuck"):
            with self.subTest(fault):
                result, _ = run("limit", fault, floor=2, short=1, REQUESTS="60")
                self.assertNotEqual(result.returncode, 0, result.stdout)


class DrainTest(unittest.TestCase):
    def test_long_answers_are_finished_while_the_replicas_step_down(self):
        result, served = run("drain", floor=1, short=1)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(len(served), 10)

    def test_a_cut_answer_or_no_step_down_fails(self):
        for fault, floor in (("cut-long", 1), (None, 2), ("stuck", 1)):
            with self.subTest(fault=fault, floor=floor):
                result, _ = run("drain", fault, floor=floor, short=1)
                self.assertNotEqual(result.returncode, 0, result.stdout)


if __name__ == "__main__":
    unittest.main()
