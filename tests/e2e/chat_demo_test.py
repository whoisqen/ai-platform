#!/usr/bin/env python3
"""Checks the logic of chat_demo.py against stub Keycloak, LibreChat and search servers; no cluster needed."""

import base64
import hashlib
import json
import pathlib
import sys
import unittest
import urllib.parse

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import chat_demo  # noqa: E402
from chat_demo import demo  # noqa: E402

USERS = {"test-support": "support-password", "test-sales": "sales-password"}


class Stub(demo.Quiet):
    """Keycloak under /realms, LibreChat under the other paths."""

    session_cookie = True

    def redirect(self, location, cookie=None):
        self.send_response(302)
        self.send_header("Location", location)
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        base = f"http://127.0.0.1:{self.server.server_port}"
        url = urllib.parse.urlsplit(self.path)
        query = dict(urllib.parse.parse_qsl(url.query))
        if url.path == "/health":
            return self.reply(200, "OK")
        if url.path == "/oauth/openid":
            args = urllib.parse.urlencode({"redirect_uri": base + "/oauth/openid/callback", "code_challenge": "none"})
            return self.redirect(f"{base}/realms/platform/protocol/openid-connect/auth?{args}")
        if url.path.endswith("/auth"):
            action = f"{base}/realms/platform/login?{url.query}".replace("&", "&amp;")
            page = f'<form id="kc-form-login" action="{action}"></form>'.encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(page)))
            self.end_headers()
            return self.wfile.write(page)
        if url.path == "/oauth/openid/callback" and query.get("code"):
            return self.redirect(base + "/", "refreshToken=stub" if self.session_cookie else None)
        return self.reply(404, {})

    def do_POST(self):
        url = urllib.parse.urlsplit(self.path)
        query = dict(urllib.parse.parse_qsl(url.query))
        body = dict(urllib.parse.parse_qsl(self.rfile.read(int(self.headers["Content-Length"])).decode()))
        if url.path.endswith("/login"):
            if USERS.get(body.get("username")) != body.get("password"):
                return self.reply(200, "wrong password")
            code = f"{body['username']}.{query['code_challenge']}"
            return self.redirect(f"{query['redirect_uri']}?code={code}")
        if url.path.endswith("/token"):
            user, challenge = body["code"].split(".")
            digest = base64.urlsafe_b64encode(hashlib.sha256(body["code_verifier"].encode()).digest()).rstrip(b"=")
            if body["client_secret"] != "client-secret" or challenge != digest.decode():
                return self.reply(401, {})
            return self.reply(200, {"access_token": "token-of-" + user.removeprefix("test-")})
        return self.reply(404, {})


class SignInTest(unittest.TestCase):
    def setUp(self):
        Stub.session_cookie = True
        server = demo.serve(Stub)
        self.base = server.__enter__()
        self.addCleanup(server.__exit__, None, None, None)
        self.platform = chat_demo.Platform(self.base, self.base + "/realms/platform", "client-secret")

    def test_employee_signs_in_to_the_chat(self):
        self.platform.sign_in("test-support", "support-password")

    def test_wrong_password_is_reported(self):
        with self.assertRaisesRegex(demo.DemoError, "password"):
            self.platform.sign_in("test-support", "no")

    def test_a_login_without_a_session_fails(self):
        Stub.session_cookie = False
        with self.assertRaisesRegex(demo.DemoError, "session"):
            self.platform.sign_in("test-support", "support-password")

    def test_access_token_of_the_chat_client(self):
        self.assertEqual(self.platform.token("test-sales", "sales-password"), "token-of-sales")


class DepartmentTest(unittest.TestCase):
    def search(self, leak):
        questions = json.loads((demo.DATA / "questions/questions.json").read_text(encoding="utf-8"))

        class Search(demo.Quiet):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if not self.headers.get("Authorization"):
                    return self.reply(401, {})
                group = self.headers["Authorization"].rsplit("-", 1)[1]
                query = body["params"]["arguments"]["query"]
                found = [{"source": q["source"].split("/")[0], "path": q["source"].split("/")[1], "text": q["answer"]}
                         for q in questions
                         if q["question"] == query and q["source"] and (leak or q["source"].startswith(group + "/"))]
                self.reply(200, {"jsonrpc": "2.0", "id": 1, "result": {"structuredContent": {"fragments": found}}})

        server = demo.serve(Search)
        url = server.__enter__()
        self.addCleanup(server.__exit__, None, None, None)
        return url, questions

    def test_departments_see_only_their_documents(self):
        url, questions = self.search(leak=False)
        demo.departments(url, lambda group: f"token-of-{group}", questions)

    def test_a_leak_is_reported(self):
        url, questions = self.search(leak=True)
        with self.assertRaisesRegex(demo.DemoError, "foreign"):
            demo.departments(url, lambda group: f"token-of-{group}", questions)


if __name__ == "__main__":
    unittest.main()
