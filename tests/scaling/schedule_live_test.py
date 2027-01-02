#!/usr/bin/env python3
"""Runs schedule_live.py against a local stub of Prometheus at fixed points of the calendar."""

import http.server
import json
import os
import pathlib
import re
import subprocess
import sys
import threading
import unittest
import urllib.parse

SCRIPT = pathlib.Path(__file__).with_name("schedule_live.py")
NIGHT = {"deepseek": (0, 0), "qwen-closed": (0, 0), "qwen-shared": (1, 1)}
PEAK = {"deepseek": (2, 2), "qwen-closed": (1, 1), "qwen-shared": (1, 1)}
DAY = {"deepseek": (1, 1), "qwen-closed": (1, 1), "qwen-shared": (1, 1)}


class Prometheus(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        query = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)["query"][0]
        name = re.search(r'deployment="([^"]+)"', query).group(1)
        result = []
        if name in self.server.state:
            spec, ready = self.server.state[name]
            result = [{"value": [0, str(spec if "spec_replicas" in query else ready)]}]
        data = json.dumps({"status": "success", "data": {"result": result}}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def run(now, state):
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Prometheus)
    server.state = state
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    env = {"PATH": os.environ["PATH"], "PROMETHEUS_URL": f"http://127.0.0.1:{server.server_port}", "NOW": now}
    try:
        return subprocess.run([sys.executable, "-B", str(SCRIPT)], env=env, capture_output=True, encoding="utf-8",
                              timeout=60, check=False)
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


class ScheduleLiveTest(unittest.TestCase):
    def check(self, now, state, code, word="PASS"):
        result = run(now, state)
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        self.assertIn(word, result.stdout)

    def test_peak_needs_two_ready_deepseek_replicas_from_10_to_17(self):
        for time in ("10:00", "13:00", "16:59"):
            with self.subTest(time):
                self.check(f"2027-01-12T{time}:00", PEAK, 0)
                self.check(f"2027-01-12T{time}:00", {**PEAK, "deepseek": (2, 1)}, 1, "FAIL deepseek")

    def test_one_replica_is_enough_outside_the_peak(self):
        self.check("2027-01-12T17:30:00", DAY, 0)
        # the second replica is still warming up before 10:00 (006 SC-006)
        self.check("2027-01-12T09:45:00", {**DAY, "deepseek": (2, 1)}, 0)

    def test_night_weekend_and_holiday_scale_down_to_the_shared_pool(self):
        for now in ("2027-01-12T23:00:00", "2027-01-16T12:00:00", "2027-03-08T12:00:00"):
            with self.subTest(now):
                self.check(now, NIGHT, 0)
                for name in ("deepseek", "qwen-closed"):
                    self.check(now, {**NIGHT, name: (1, 0)}, 1, f"FAIL {name}")
                self.check(now, {**NIGHT, "qwen-shared": (0, 0)}, 1, "FAIL qwen-shared")

    def test_a_missing_series_proves_nothing(self):
        self.check("2027-01-12T23:00:00", {"qwen-shared": (1, 1)}, 2, "NOT VERIFIED")

    def test_a_date_outside_the_calendar_is_refused(self):
        self.assertNotEqual(run("2030-01-08T12:00:00", PEAK).returncode, 0)


if __name__ == "__main__":
    unittest.main()
