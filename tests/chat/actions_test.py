#!/usr/bin/env python3
"""Drafts, confirmation and bypass attempts against the actions MCP server and its imitations."""

import base64
import json
import os
import re
import socket
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
VERSION = "2026-07-28"
# The text of an employee's request, which must never reach the server log.
SUMMARY = "Не працює експорт canary-7d21"
WORK = Path()
BINARY = Path()

JIRA = {"system": "jira", "action": "create_issue", "fields": {"project": "SUP", "summary": SUMMARY}}
CRM = {"system": "crm", "action": "add_note", "fields": {"customer": "demo-client", "note": "Передзвонити у п'ятницю"}}
HELPDESK = {"system": "helpdesk", "action": "reply", "fields": {"ticket": "T-1", "text": "Дякуємо, перевіряємо"}}
ACCEPT = {"action": "accept", "content": {}}


def b64(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


class Issuer:
    def __init__(self):
        self.key = WORK / "issuer.pem"
        subprocess.run(["openssl", "genrsa", "-out", self.key, "2048"], check=True, capture_output=True)
        out = subprocess.run(["openssl", "rsa", "-in", self.key, "-noout", "-modulus"], check=True, capture_output=True, text=True)
        modulus = bytes.fromhex(out.stdout.strip().split("=")[1])
        jwks = json.dumps({"keys": [{"kty": "RSA", "alg": "RS256", "kid": "k", "n": b64(modulus), "e": "AQAB"}]}).encode()

        class Keys(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Length", str(len(jwks)))
                self.end_headers()
                self.wfile.write(jwks)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Keys)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def token(self, subject, *groups):
        claims = {"iss": self.url, "aud": "chat", "sub": subject, "exp": int(time.time()) + 600, "groups": list(groups)}
        head = b64(json.dumps({"alg": "RS256", "kid": "k"}).encode()) + "." + b64(json.dumps(claims).encode())
        signed = subprocess.run(["openssl", "dgst", "-sha256", "-sign", self.key], input=head.encode(), check=True, capture_output=True)
        return head + "." + b64(signed.stdout)


class Actions(unittest.TestCase):
    imitations = "1"

    def setUp(self):
        self.issuer = Issuer()
        self.addCleanup(self.issuer.server.server_close)
        self.addCleanup(self.issuer.server.shutdown)
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        self.url = f"http://127.0.0.1:{port}"
        self.log = WORK / f"actions-{port}.log"
        env = {
            **os.environ, "MCP_OIDC_ISSUER": self.issuer.url, "MCP_OIDC_JWKS_URL": self.issuer.url,
            "MCP_OIDC_AUDIENCE": "chat", "MCP_LISTEN_ADDR": f"127.0.0.1:{port}", "MCP_ACTIONS_IMITATIONS": self.imitations,
        }
        output = open(self.log, "wb")
        process = subprocess.Popen([BINARY], env=env, stdout=output, stderr=output)

        def stop():
            process.terminate()
            process.wait(timeout=20)
            output.close()

        self.addCleanup(stop)
        for _ in range(100):
            try:
                socket.create_connection(("127.0.0.1", port), 0.2).close()
                return
            except OSError:
                time.sleep(0.1)
        self.fail(f"actions did not start: {self.log.read_text()}")

    def call(self, token, tool, arguments, version=VERSION, **extra):
        params = {"name": tool, "arguments": arguments, **extra}
        headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream", "Mcp-Protocol-Version": version}
        if token:
            headers["Authorization"] = "Bearer " + token
        if version == VERSION:
            headers |= {"Mcp-Method": "tools/call", "Mcp-Name": tool}
            params["_meta"] = {
                "io.modelcontextprotocol/protocolVersion": version,
                "io.modelcontextprotocol/clientInfo": {"name": "test", "version": "0"},
                "io.modelcontextprotocol/clientCapabilities": {"elicitation": {"form": {}}},
            }
        body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": params}).encode()
        try:
            with urllib.request.urlopen(urllib.request.Request(self.url, body, headers), timeout=10) as answer:
                text = answer.read().decode()
        except urllib.error.HTTPError as error:
            text = error.read().decode()
            if error.code in (401, 403):
                return {"status": error.code}
        data = [line[5:] for line in text.splitlines() if line.startswith("data:")]
        message = json.loads(data[-1] if data else text)
        return message.get("result") or {"isError": True, "content": [{"text": message["error"]["message"]}]}

    def draft(self, token, request=JIRA):
        result = self.call(token, "draft_action", request)
        self.assertFalse(result.get("isError"), result)
        return result["structuredContent"]

    def ask(self, token, code):
        result = self.call(token, "confirm_action", {"code": code})
        self.assertEqual(result.get("resultType"), "input_required", result)
        return result

    def answer(self, token, code, asked, response=ACCEPT):
        (key,) = asked["inputRequests"]
        return self.call(token, "confirm_action", {"code": code}, inputResponses={key: response}, requestState=asked["requestState"])

    def writes(self):
        return re.findall(r"INFO action written .*", self.log.read_text())

    def assertRefused(self, result, code):
        self.assertTrue(result.get("isError"), result)
        self.assertIn(code, result["content"][0]["text"])

    def test_draft_changes_nothing(self):
        token = self.issuer.token("alice", "support")
        draft = self.draft(token)
        self.assertEqual((draft["system"], draft["action"], draft["fields"]), ("jira", "create_issue", JIRA["fields"]))
        self.assertGreaterEqual(len(draft["code"]), 20)
        self.assertEqual(self.writes(), [])

    def test_confirmation_writes_once_as_the_employee(self):
        token = self.issuer.token("alice", "support")
        code = self.draft(token)["code"]
        asked = self.ask(token, code)
        (request,) = asked["inputRequests"].values()
        self.assertIn(SUMMARY, request["params"]["message"])
        self.assertEqual(self.writes(), [])
        result = self.answer(token, code, asked)
        self.assertEqual(result["structuredContent"], {"system": "jira", "id": "JIRA-1", "author": "alice"}, result)
        self.assertRefused(self.answer(token, code, asked), "not_found")
        (write,) = self.writes()
        self.assertIn("author=alice", write)
        self.assertNotIn("canary", self.log.read_text())

    def test_every_system_has_an_imitation(self):
        token = self.issuer.token("boss", "management", "support")
        for request, identifier in ((JIRA, "JIRA-1"), (CRM, "CRM-1"), (HELPDESK, "HELPDESK-1")):
            code = self.draft(token, request)["code"]
            result = self.answer(token, code, self.ask(token, code))
            self.assertEqual(result["structuredContent"]["id"], identifier, result)

    def test_model_cannot_confirm_by_itself(self):
        token = self.issuer.token("alice", "support")
        code = self.draft(token)["code"]
        for arguments in ({"code": code}, {"code": code, "confirmed": True}, {"code": code, "inputResponses": {"confirm": ACCEPT}}):
            result = self.call(token, "confirm_action", arguments)
            self.assertNotIn("structuredContent", result, result)
        # An answer nobody was asked for, and an answer with a made-up state.
        for extra in ({}, {"requestState": "guess"}):
            self.assertRefused(self.call(token, "confirm_action", {"code": code}, inputResponses={"confirm": ACCEPT}, **extra), "confirmation_required")
        self.assertEqual(self.writes(), [])

    def test_client_without_elicitation_cannot_write(self):
        token = self.issuer.token("alice", "support")
        # The older protocol itself works, so the refusal below is about the confirmation.
        drafted = self.call(token, "draft_action", JIRA, version="2025-11-25")
        code = drafted["structuredContent"]["code"]
        result = self.call(token, "confirm_action", {"code": code}, version="2025-11-25")
        self.assertRefused(result, "does not support elicitation")
        forged = self.call(token, "confirm_action", {"code": code}, version="2025-11-25", inputResponses={"confirm": ACCEPT}, requestState="guess")
        self.assertTrue(forged.get("isError"), forged)
        self.assertEqual(self.writes(), [])

    def test_refusal_writes_nothing(self):
        token = self.issuer.token("alice", "support")
        code = self.draft(token)["code"]
        for response in ({"action": "cancel"}, {"action": "decline"}):
            self.assertRefused(self.answer(token, code, self.ask(token, code), response), "confirmation_required")
        self.assertRefused(self.call(token, "confirm_action", {"code": code}), "not_found")
        self.assertEqual(self.writes(), [])

    def test_state_of_one_draft_does_not_confirm_another(self):
        token = self.issuer.token("alice", "support")
        first, second = self.draft(token)["code"], self.draft(token)["code"]
        asked = self.ask(token, first)
        self.assertRefused(self.answer(token, second, asked), "confirmation_required")
        self.assertEqual(self.writes(), [])

    def test_another_employee_cannot_confirm(self):
        owner, other = self.issuer.token("alice", "support"), self.issuer.token("bob", "support")
        code = self.draft(owner)["code"]
        asked = self.ask(owner, code)
        self.assertRefused(self.call(other, "confirm_action", {"code": code}), "not_found")
        self.assertRefused(self.answer(other, code, asked), "not_found")
        self.assertEqual(self.writes(), [])

    def test_rights_in_the_system_are_checked_twice(self):
        self.assertRefused(self.call(self.issuer.token("eve", "sales"), "draft_action", JIRA), "forbidden")
        self.assertRefused(self.call(self.issuer.token("eve", "support"), "draft_action", CRM), "forbidden")
        code = self.draft(self.issuer.token("alice", "support"))["code"]
        moved = self.issuer.token("alice", "hr")
        self.assertRefused(self.call(moved, "confirm_action", {"code": code}), "forbidden")
        self.assertEqual(self.writes(), [])

    def test_bad_drafts_are_refused(self):
        token = self.issuer.token("alice", "support")
        for request in (
            {**JIRA, "system": "mail"},
            {**JIRA, "action": "delete_issue"},
            {**JIRA, "fields": {"project": "SUP"}},
            {**JIRA, "fields": {**JIRA["fields"], "author": "bob"}},
            {**JIRA, "fields": {**JIRA["fields"], "summary": " "}},
            {**JIRA, "fields": {**JIRA["fields"], "summary": "x" * 20000}},
        ):
            self.assertRefused(self.call(token, "draft_action", request), "invalid_action")
        self.assertEqual(self.writes(), [])

    def test_forged_token_is_refused(self):
        head, _, signature = self.issuer.token("eve", "support").split(".")
        claims = {"iss": self.issuer.url, "aud": "chat", "sub": "alice", "exp": int(time.time()) + 600, "groups": ["support"]}
        payload = b64(json.dumps(claims).encode())
        unsigned = b64(json.dumps({"alg": "none"}).encode()) + "." + payload + "."
        for token in (f"{head}.{payload}.{signature}", unsigned):
            self.assertEqual(self.call(token, "draft_action", JIRA), {"status": 401})

    def test_token_is_required(self):
        self.assertEqual(self.call("", "draft_action", JIRA), {"status": 401})


class Disabled(Actions):
    """Without imitations the server must not pretend to write."""

    imitations = ""

    def test_draft_is_unavailable(self):
        self.assertRefused(self.call(self.issuer.token("alice", "support"), "draft_action", JIRA), "unavailable")


# Only its own test runs for the disabled server.
for name in [n for n in dir(Actions) if n.startswith("test_")]:
    setattr(Disabled, name, None)


def setUpModule():
    global WORK, BINARY
    work = tempfile.TemporaryDirectory()
    unittest.addModuleCleanup(work.cleanup)
    WORK = Path(work.name)
    BINARY = WORK / "actions"
    subprocess.run(["go", "-C", ROOT / "apps/mcp-servers", "build", "-o", BINARY, "./cmd/actions"], check=True)


if __name__ == "__main__":
    unittest.main()
