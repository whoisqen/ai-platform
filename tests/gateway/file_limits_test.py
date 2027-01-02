#!/usr/bin/env python3
"""Gateway file limits (007 T009): the Lua filter in a real Envoy. Needs docker, helm and PyYAML."""

import json
import pathlib
import re
import subprocess
import tempfile
import time
import unittest
import urllib.error
import urllib.request

import yaml

REPO = pathlib.Path(__file__).resolve().parents[2]
CHART = REPO / "apps/gateway/chart"
LIMITS = REPO / "apps/gateway/file-limits/values.yaml"


def render(*extra):
    out = subprocess.run(
        ["helm", "template", "gateway", str(CHART), "--namespace", "envoy-gateway-system",
         "--values", str(REPO / "apps/gateway/routes.yaml"), *extra],
        capture_output=True, encoding="utf-8", check=True,
    ).stdout
    return [d for d in yaml.safe_load_all(out) if d]


def envoy_config(lua):
    address = {"socket_address": {"address": "0.0.0.0", "port_value": 8080}}
    manager = {
        "@type": "type.googleapis.com/envoy.extensions.filters.network.http_connection_manager.v3.HttpConnectionManager",
        "stat_prefix": "test",
        "route_config": {"virtual_hosts": [{"name": "all", "domains": ["*"], "routes": [
            {"match": {"prefix": "/"}, "direct_response": {"status": 200, "body": {"inline_string": "model"}}}]}]},
        "http_filters": [
            {"name": "envoy.filters.http.lua", "typed_config": {
                "@type": "type.googleapis.com/envoy.extensions.filters.http.lua.v3.Lua",
                "default_source_code": {"inline_string": lua}}},
            {"name": "envoy.filters.http.router", "typed_config": {
                "@type": "type.googleapis.com/envoy.extensions.filters.http.router.v3.Router"}},
        ],
    }
    return {"static_resources": {"listeners": [{
        "name": "test", "address": address, "per_connection_buffer_limit_bytes": 50 * 1024 * 1024,
        "filter_chains": [{"filters": [{"name": "envoy.filters.network.http_connection_manager", "typed_config": manager}]}],
    }]}}


def part(kind, **fields):
    return {"type": kind, **fields}


def image(url="data:image/png;base64,AAAA"):
    return part("image_url", image_url={"url": url})


def chat(*messages):
    return {"model": "local-chat", "messages": [{"role": r, "content": c} for r, c in messages]}


class RenderTest(unittest.TestCase):
    @staticmethod
    def scripts(*extra):
        return [lua for d in render(*extra) if d["kind"] == "EnvoyExtensionPolicy" for lua in d["spec"]["lua"]]

    def test_policy_targets_the_gateway(self):
        (policy,) = [d for d in render("--values", str(LIMITS)) if d["kind"] == "EnvoyExtensionPolicy"]
        self.assertEqual(policy["spec"]["targetRefs"],
                         [{"group": "gateway.networking.k8s.io", "kind": "Gateway", "name": "models"}])
        # The last script: the department label of the token check comes before it.
        lua = policy["spec"]["lua"][-1]
        self.assertEqual(lua["type"], "Inline")
        self.assertIn("file_limit", lua["inline"])

    def test_absent_without_its_values(self):
        self.assertEqual([lua for lua in self.scripts() if "file_limit" in lua["inline"]], [])


class FilterTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        image_name = yaml.safe_load((CHART / "values.yaml").read_text(encoding="utf-8"))["images"]["envoy"]
        lua = yaml.safe_load(LIMITS.read_text(encoding="utf-8"))["fileLimits"]["lua"]
        config = json.dumps(envoy_config(lua))
        cls.container = subprocess.run(
            ["docker", "run", "-d", "--rm", "-p", "127.0.0.1::8080", "--read-only", "--cap-drop", "ALL", "--memory", "512m",
             image_name, "--config-yaml", config, "--log-level", "warn"],
            capture_output=True, encoding="utf-8", check=True,
        ).stdout.strip()
        cls.addClassCleanup(subprocess.run, ["docker", "stop", cls.container], capture_output=True, check=False)
        published = subprocess.run(["docker", "port", cls.container, "8080/tcp"],
                                   capture_output=True, encoding="utf-8", check=True).stdout.split()[0]
        cls.url = f"http://{published}/v1/chat/completions"
        for _ in range(60):
            try:
                cls.post({"messages": []})
                return
            except OSError:
                time.sleep(1)
        raise AssertionError("Envoy did not start")

    @classmethod
    def post(cls, body):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        request = urllib.request.Request(cls.url, data=data, headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                return response.status, response.read().decode()
        except urllib.error.HTTPError as error:
            return error.code, error.read().decode()

    def assertAllowed(self, body):
        self.assertEqual(self.post(body), (200, "model"))

    def assertRefused(self, body, status, words):
        got, text = self.post(body)
        self.assertEqual(got, status, text)
        error = json.loads(text)["error"]
        self.assertEqual(error["type"], "file_limit")
        self.assertRegex(error["message"], re.escape(words))

    def test_plain_requests_pass(self):
        self.assertAllowed(chat(("system", "be brief"), ("user", 'quotes " and \\ and {"type": "image_url"}')))
        self.assertAllowed(chat(("user", [part("text", text="hi"), image()])))

    def test_fifty_images_per_message(self):
        self.assertAllowed(chat(("user", [image()] * 50)))
        self.assertRefused(chat(("user", [image()] * 51)), 413, "50 images")

    def test_only_the_new_message_is_counted(self):
        self.assertAllowed(chat(("user", [image()] * 40), ("assistant", "seen"), ("user", [image()] * 40)))

    def test_one_video(self):
        video = part("video_url", video_url={"url": "data:video/mp4;base64,AAAA"})
        self.assertAllowed(chat(("user", [video])))
        self.assertRefused(chat(("user", [video, video])), 413, "1 video")

    def test_archives_and_executables(self):
        for file in (
            {"filename": "a.zip", "file_data": "data:application/pdf;base64,AAAA"},
            {"filename": "SETUP.EXE", "file_data": "AAAA"},
            {"filename": "report.pdf", "file_data": "data:application/x-tar;base64,AAAA"},
            # Windows drops trailing dots and spaces, so these are still executables.
            {"filename": "setup.exe.", "file_data": "AAAA"},
            {"filename": "setup.exe ", "file_data": "AAAA"},
        ):
            self.assertRefused(chat(("user", [part("file", file=file)])), 415, "Archives and executables")
        self.assertRefused(chat(("user", [image("data:application/zip;base64,AAAA")])), 415, "Archives")
        self.assertAllowed(chat(("user", [part("file", file={"filename": "a.pdf", "file_data": "AAAA"})])))

    def test_a_very_long_file_name_is_refused(self):
        file = {"filename": "a" * (3 * 1024 * 1024) + ".pdf", "file_data": "AAAA"}
        self.assertRefused(chat(("user", [part("file", file=file)])), 415, "File name is too long")

    def test_values_longer_than_the_kept_part_are_still_recognised(self):
        url = "data:application/zip;base64," + "A" * 3_000_000
        self.assertRefused(chat(("user", [image(url)])), 415, "Archives")
        self.assertRefused(chat(("user", [part("image_url", image_url=url)])), 415, "Archives")
        padded = {"filename": "." * 1_500_000 + ".exe" + " " * 100_000, "file_data": "AAAA"}
        self.assertRefused(chat(("user", [part("file", file=padded)])), 415, "Archives")

    def test_long_run_of_dots_is_checked_quickly(self):
        self.assertAllowed(chat(("user", [part("file", file={"filename": "." * 1_000_000 + "a", "file_data": "AAAA"})])))

    def test_escaped_names_are_still_recognised(self):
        body = json.dumps(chat(("user", [image()] * 51))).replace("image_url", "image\\u005furl").encode()
        self.assertRefused(body, 413, "50 images")

    def test_unreadable_body_is_refused(self):
        for body in (b"{", b'{"messages": [} ', b"not json", b"[" * 2000):
            status, text = self.post(body)
            self.assertEqual(status, 400, text)

    def test_large_image_passes(self):
        self.assertAllowed(chat(("user", [image("data:image/png;base64," + "A" * 45_000_000)])))


if __name__ == "__main__":
    unittest.main()
