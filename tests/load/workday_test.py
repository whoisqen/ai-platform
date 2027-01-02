"""Runs workday.js with compressed phases against a local stub; needs k6 on PATH, no platform."""

import json
import os
import pathlib
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.parse
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import evaluate

HERE = pathlib.Path(__file__).resolve().parent
# concurrent generations per flow, tests/load/model.md
PEAK = {"agent": 70, "chat": 30, "search": 10, "files": 5}


class Stub(ThreadingHTTPServer):
    request_queue_size = 512
    daemon_threads = True

    def __init__(self, fault=None):
        super().__init__(("127.0.0.1", 0), Handler)
        self.fault = fault
        self.lock = threading.Lock()
        self.active, self.peak, self.calls = Counter(), Counter(), Counter()
        self.peak_total = 0
        # (Authorization header, model, group of the user) of every chat request
        self.sent = set()


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def reply(self, status, body, kind="application/json"):
        data = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        flow = self.headers.get("X-Load-Flow", "")
        stub = self.server
        if self.path == "/token":
            form = urllib.parse.parse_qs(raw.decode())
            with stub.lock:
                stub.calls["/token"] += 1
            self.reply(200, json.dumps({"access_token": "fresh-" + form["refresh_token"][0]}))
            return
        if self.path != "/v1/chat/completions":
            with stub.lock:
                stub.calls[self.path] += 1
            self.reply(200, '{"jsonrpc":"2.0","id":1,"result":{"content":[]}}')
            return
        body = json.loads(raw)
        with stub.lock:
            stub.sent.add((self.headers.get("Authorization"), body["model"], body["user"].split("-")[1]))
            stub.calls[flow] += 1
            stub.active[flow] += 1
            stub.peak[flow] = max(stub.peak[flow], stub.active[flow])
            stub.peak_total = max(stub.peak_total, sum(stub.active.values()))
            agents = stub.active["agent"]
        # leave the count before the reply, or the next request of the same client overlaps this one
        try:
            slow = stub.fault == "slow-chat" and flow == "chat" and agents > 0
            time.sleep(2.0 if slow else 1.0)
        finally:
            with stub.lock:
                stub.active[flow] -= 1
        if stub.fault == "errors" and flow == "agent":
            self.reply(503, "{}")
            return
        done = "" if stub.fault == "truncated" and flow == "files" else "data: [DONE]\n\n"
        self.reply(200, 'data: {"choices":[{"delta":{"content":"ok"}}]}\n\n' + done, "text/event-stream")


class WorkdayTest(unittest.TestCase):
    def run_load(self, fault=None, **extra):
        self.assertTrue(shutil.which("k6"), "k6 is not on PATH")
        stub = Stub(fault)
        threading.Thread(target=stub.serve_forever, daemon=True).start()
        self.addCleanup(stub.server_close)
        self.addCleanup(stub.shutdown)
        base = f"http://127.0.0.1:{stub.server_address[1]}"
        with tempfile.TemporaryDirectory() as work:
            summary = pathlib.Path(work) / "summary.json"
            env = {
                "PATH": os.environ["PATH"],
                "HOME": work,
                "BASE_URL": f"{base}/v1",
                "SEARCH_URL": f"{base}/mcp",
                "FILES_URL": f"{base}/files",
                "MODEL_AGENT": "stub-code",
                "MODEL_CHAT": "stub-shared",
                "TIME_SCALE": "0.01",
                "PROMPT_SCALE": "0.01",
                "SUMMARY": str(summary),
                **extra,
            }
            env = {key: value.replace("STUB", base) if value else value for key, value in env.items() if value is not None}
            result = subprocess.run(["bash", str(HERE / "run.sh")], env=env, capture_output=True, text=True, timeout=240)
            data = json.loads(summary.read_text()) if summary.exists() else None
        return result, stub, data

    def test_full_day_passes_and_reaches_the_target_concurrency(self):
        result, stub, data = self.run_load()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(dict(stub.peak), PEAK)
        # a closed loop leaves a gap between two requests of one unit, so the total may miss a few at any instant
        self.assertGreaterEqual(stub.peak_total, 108)
        self.assertLessEqual(stub.peak_total, 115)
        self.assertGreater(stub.calls["/mcp"], 0)
        self.assertGreater(stub.calls["/files"], 0)
        for phase in ("P2", "P3", "P4"):
            self.assertIn(f"load_errors{{phase:{phase}}}", data["metrics"])
        self.assertIn("F5 chat latency", result.stdout)

    def test_server_errors_of_one_flow_fail_the_run(self):
        result, _, _ = self.run_load("errors")
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("FAIL", result.stdout)

    def test_truncated_answers_fail_the_run(self):
        result, _, _ = self.run_load("truncated")
        self.assertNotEqual(result.returncode, 0, result.stdout)

    def test_chat_slowdown_from_agents_fails_the_run(self):
        result, _, _ = self.run_load("slow-chat")
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertRegex(result.stdout, r"FAIL.*F5")

    def test_missing_search_and_files_are_not_skipped_silently(self):
        result, stub, _ = self.run_load(SEARCH_URL=None, FILES_URL=None)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(sum(stub.calls.values()), 0)

    def test_inline_only_run_reports_what_it_left_out(self):
        result, _, _ = self.run_load(SEARCH_URL=None, FILES_URL=None, INLINE_ONLY="1", PHASES="P1,P2,P5")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("NOT VERIFIED", result.stdout)


    def test_every_department_uses_its_own_token_and_model(self):
        tokens = {f"TOKEN_{g.upper()}": f"t-{g}" for g in ("developers", "support", "sales", "hr", "accounting")}
        result, stub, _ = self.run_load(PHASES="P1,P2,P3,P5", MODEL_CLOSED="stub-closed", TOKEN="t-other", **tokens)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        for header, model, group in stub.sent:
            closed = group in ("hr", "accounting", "management")
            expected = "stub-closed" if closed else ("stub-code" if model == "stub-code" else "stub-shared")
            self.assertEqual(model, expected, group)
            self.assertEqual(header, f"Bearer t-{group}" if f"TOKEN_{group.upper()}" in tokens else "Bearer t-other")
        # the chat, search and files flows reach every department, not only the developers
        self.assertEqual({group for _, _, group in stub.sent}, {"developers", "support", "sales", "product",
                                                                "marketing", "accounting", "hr", "management"})

    def test_expiring_tokens_are_refreshed(self):
        refresh = {f"REFRESH_TOKEN_{g.upper()}": f"r-{g}" for g in
                   ("developers", "support", "sales", "product", "marketing", "accounting", "hr", "management")}
        result, stub, _ = self.run_load(PHASES="P1,P2,P5", TOKEN_URL="STUB/token", TOKEN_CLIENT_ID="load",
                                        REFRESH_SECONDS="2", **refresh)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual({header for header, _, group in stub.sent}, {f"Bearer fresh-r-{g}" for _, _, g in stub.sent})
        # more refreshes than units, so a token was fetched again during the run
        self.assertGreater(stub.calls["/token"], 45)
        self.assertNotIn("r-developers", result.stdout + result.stderr)


class TargetTest(unittest.TestCase):
    """The knowledge answer target of 007 SC-009 on a summary written by hand."""

    def lines(self, slo, knowledge):
        metrics = {f"knowledge_duration{{phase:{phase}}}": {"values": {"p(95)": knowledge}}
                   for phase in ("P2", "P3", "P4") if knowledge}
        load = {"phases": ["P2", "P3", "P4"], "models": {"agent": "a", "chat": "c"}, "inlineOnly": False,
                "timeScale": 1, "promptScale": 1, "slo": slo}
        return evaluate.knowledge({"metrics": metrics, "load": load})

    def test_the_target_is_enforced_only_when_asked_for(self):
        lines, failed = self.lines(False, 20000)
        self.assertFalse(failed)
        self.assertIn("NOT VERIFIED F7", "\n".join(lines))
        lines, failed = self.lines(True, 20000)
        self.assertTrue(failed)
        self.assertIn("FAIL F7", "\n".join(lines))
        self.assertFalse(self.lines(True, 9000)[1])

    def test_no_knowledge_answers_fail_a_run_that_asks_for_the_target(self):
        self.assertTrue(self.lines(True, None)[1])


if __name__ == "__main__":
    unittest.main()
