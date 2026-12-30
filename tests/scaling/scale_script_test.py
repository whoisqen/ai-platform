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

    def __init__(self, fault):
        super().__init__(("127.0.0.1", 0), Handler)
        self.fault = fault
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
        wanted = min(4, math.ceil(self.load() / 7))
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
        time.sleep(0.2)
        with server.lock:
            server.active -= 1
        if server.fault == "drop" and number == 5:
            self.reply(500, {})
            return
        finish = None if server.fault == "cut" else "stop"
        self.reply(200, {"model": answered, "choices": [{"finish_reason": finish}]})


def run(scenario, fault=None, **env):
    server = Platform(fault)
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


if __name__ == "__main__":
    unittest.main()
