#!/usr/bin/env python3
"""The rendered chart in Agent Router and Envoy with a fake model server (005 T010, T023); needs docker."""

import http.client
import json
import socket
import time
import unittest

import yaml

import render as gateway
import standalone
from routing_test import CLOSED, SHARED


class RuntimeTest(unittest.TestCase):
    """Token check, model choice, cache salt and cancellation on the running gateway."""

    @classmethod
    def setUpClass(cls):
        cls.gateway = standalone.Gateway(cls)

    def test_the_standalone_image_is_the_pinned_agent_router(self):
        chart = yaml.safe_load((gateway.REPO / "platform/network/agent-router/Chart.yaml").read_text())
        versions = {d["name"]: d["version"] for d in chart["dependencies"]}
        self.assertEqual(versions["ai-gateway-helm"], standalone.AIGW_VERSION)

    def test_rights_are_checked(self):
        for model, groups, status in [("general", None, 401), ("general", ["hr"], 403), ("qwen-closed", ["support"], 403),
                                      ("code", ["support"], 403), ("deepseek", ["developers"], 403)]:
            self.assertEqual(self.gateway.post(model, groups)[0], status, (model, groups))

    def test_the_model_name_chooses_the_server(self):
        for model, groups, server in [("code", ["developers"], "deepseek"), ("reasoning", ["developers"], "deepseek"),
                                      ("general", ["support"], "qwen-shared"), ("qwen-closed", ["hr"], "qwen-closed")]:
            self.assertEqual(self.gateway.sent(model, groups)["model"], server, model)

    def test_each_department_reaches_the_model_with_its_own_cache_salt(self):
        forged = {"x-department": "hr", "x-authz-tenant-id": "management"}
        for model, groups in [("general", SHARED[:-1]), ("qwen-closed", CLOSED)]:
            for group in groups:
                for mode, thinking in [({}, False), ({"x-reasoning": "on"}, True)]:
                    sent = self.gateway.sent(model, [group], {**forged, **mode}, cache_salt="developers")
                    got = (sent.get("cache_salt"), sent["chat_template_kwargs"]["enable_thinking"])
                    self.assertEqual(got, (group, thinking), (model, group, mode))

    def test_a_role_without_a_department_shares_no_cache_with_one(self):
        sent = self.gateway.sent("general", ["platform-admins"], {"x-department": "hr"}, cache_salt="support")
        self.assertEqual(sent["cache_salt"], "no-department-general")

    def test_developer_routes_keep_the_developers_salt(self):
        for model in ["code", "reasoning"]:
            self.assertEqual(self.gateway.sent(model, ["developers"], cache_salt="hr")["cache_salt"], "developers", model)

    def wait_for(self, event, prompt, seconds):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if (event, prompt) in self.gateway.events():
                return True
            time.sleep(0.1)
        return False

    def open(self, prompt, **fields):
        body = {"model": "general", "messages": [{"role": "user", "content": prompt}], **fields}
        connection = http.client.HTTPConnection(*self.gateway.address, timeout=30)
        self.addCleanup(connection.close)
        connection.request("POST", gateway.CHAT, json.dumps(body), self.gateway.headers(["support"]))
        return connection

    def test_a_client_that_stays_lets_the_generation_finish(self):
        connection = self.open("stream kept", stream=True)
        self.assertIn(b"[DONE]", connection.getresponse().read())
        self.assertTrue(self.wait_for("finished", "stream kept", 10))
        self.assertNotIn(("cancelled", "stream kept"), self.gateway.events())

    def test_closing_a_stream_stops_the_generation(self):
        connection = self.open("stream closed", stream=True)
        sock = connection.sock
        response = connection.getresponse()
        self.assertTrue(response.readline().startswith(b"data: "))
        sock.shutdown(socket.SHUT_RDWR)
        self.assertTrue(self.wait_for("cancelled", "stream closed", 3))
        self.assertNotIn(("finished", "stream closed"), self.gateway.events())

    def test_closing_before_the_answer_stops_the_generation(self):
        connection = self.open("wait closed")
        self.assertTrue(self.wait_for("started", "wait closed", 10))
        connection.sock.shutdown(socket.SHUT_RDWR)
        self.assertTrue(self.wait_for("cancelled", "wait closed", 3))
        self.assertNotIn(("finished", "wait closed"), self.gateway.events())


if __name__ == "__main__":
    unittest.main()
