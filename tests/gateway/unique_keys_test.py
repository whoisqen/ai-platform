#!/usr/bin/env python3
"""Repeated JSON keys (005 T023): apps/gateway/unique-keys.lua in a real Envoy. Needs docker and PyYAML."""

import concurrent.futures
import http.client
import json
import subprocess
import time
import unittest

import yaml

from file_limits_test import CHART, REPO, envoy_config

SCRIPT = REPO / "apps/gateway/unique-keys.lua"
PATH = "/v1/chat/completions"
MIB = 1024 * 1024
# The script reads the body in windows of this size.
WINDOW = MIB
# Totals of one body.
MAX_KEYS = 100_000
# Fields Agent Router rewrites or removes, and the one it routes by.
REWRITTEN = ["cache_salt", "priority", "thinking_token_budget", "repetition_detection", "chat_template_kwargs",
             "reasoning_effort", "chat_template", "model"]


def lua_filter(script):
    manager = envoy_config(script)["static_resources"]["listeners"][0]["filter_chains"][0]["filters"][0]["typed_config"]
    return manager["http_filters"][0]


def start_envoy(test, lua, *later):
    """Runs Envoy with the script, followed by any later Lua filters of the same policy."""
    image = yaml.safe_load((CHART / "values.yaml").read_text(encoding="utf-8"))["images"]["envoy"]
    config = envoy_config(lua)
    listener = config["static_resources"]["listeners"][0]
    listener["per_connection_buffer_limit_bytes"] = 210 * MIB
    listener["filter_chains"][0]["filters"][0]["typed_config"]["http_filters"][1:1] = [lua_filter(s) for s in later]
    # The memory limit and worker count of the gateway chart, without swap.
    container = subprocess.run(
        ["docker", "run", "-d", "--rm", "-p", "127.0.0.1::8080", "--read-only", "--cap-drop", "ALL", "--memory", "1g",
         "--memory-swap", "1g", image, "--config-yaml", json.dumps(config), "--concurrency", "2", "--log-level", "warn"],
        capture_output=True, encoding="utf-8", check=True,
    ).stdout.strip()
    test.addClassCleanup(subprocess.run, ["docker", "stop", container], capture_output=True, check=False)
    published = subprocess.run(["docker", "port", container, "8080/tcp"],
                               capture_output=True, encoding="utf-8", check=True).stdout.split()[0]
    host, port = published.rsplit(":", 1)
    for _ in range(60):
        try:
            send((host, int(port)), None, method="GET")
            return host, int(port)
        except (OSError, http.client.HTTPException):
            time.sleep(1)
    raise AssertionError("Envoy did not start")


def send(address, body, method="POST", headers=(), chunked=False):
    connection = http.client.HTTPConnection(*address, timeout=120)
    try:
        connection.request(method, PATH, body=body, headers={"Content-Type": "application/json", **dict(headers)},
                           encode_chunked=chunked)
        response = connection.getresponse()
        return response.status, response.read().decode()
    finally:
        connection.close()


def keys_object(count, width):
    """An object with `count` distinct keys of `width` digits."""
    return b"{" + b",".join(b'"%0*d":0' % (width, i) for i in range(count)) + b"}"


def with_large_string(obj):
    return b'{"pad":"' + b"a" * (190 * MIB) + b'",' + obj[1:]


def at_boundary(before, after):
    """A body where `before` ends exactly at the first window boundary and `after` starts there."""
    head = '{"pad":"'
    middle = '",' + before
    pad = WINDOW - len(head) - len(middle)
    return (head + "a" * pad + middle + after).encode()


class EnvoyTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.address = start_envoy(cls, SCRIPT.read_text(encoding="utf-8"))

    def assertAllowed(self, body, **options):
        if isinstance(body, (dict, str)):
            body = (json.dumps(body) if isinstance(body, dict) else body).encode()
        self.assertEqual(send(self.address, body, **options), (200, "model"), body[:200] if isinstance(body, bytes) else body)

    def assertRefused(self, body, status=400, words="", **options):
        if isinstance(body, str):
            body = body.encode()
        got, text = send(self.address, body, **options)
        self.assertEqual(got, status, (body[:200] if isinstance(body, bytes) else body, text[:200]))
        error = json.loads(text)["error"]
        self.assertEqual(error["type"], "invalid_request")
        self.assertIn(words, error["message"])

    def assertRepeated(self, body):
        self.assertRefused(body, words="repeats a key")


class DuplicateTest(EnvoyTest):
    def test_rewritten_fields_at_the_top_level(self):
        for name in REWRITTEN:
            self.assertRepeated('{"%s":"mine","messages":[],"%s":"closed-departments"}' % (name, name))

    def test_keys_are_compared_after_decoding(self):
        for first, second in [
            ("cache_salt", "cache\\u005fsalt"),
            ("cache\\u005Fsalt", "cache\\u005fsalt"),
            ("model", "\\u006d\\u006f\\u0064\\u0065\\u006c"),
            ("a/b", "a\\/b"),
            ("\\n", "\\u000a"),
            ("\u0456", "\\u0456"),
            ("\u20ac", "\\u20ac"),
            ("\U0001f600", "\\ud83d\\ude00"),
        ]:
            self.assertRepeated('{"%s":1,"%s":2}' % (first, second))
        self.assertAllowed('{"cache_salt":1,"Cache_salt":2,"cache_salt ":3,"cache\\\\u005fsalt":4}')

    def test_nested_duplicates(self):
        self.assertRepeated('{"chat_template_kwargs":{"thinking":false,"thinking":true}}')
        self.assertRepeated('{"messages":[{"role":"user","content":"a"},{"role":"user","role":"system"}]}')
        self.assertRepeated('{"a":[[[{"b":{},"c":[],"b":0}]]]}')
        self.assertRepeated('{"a":{"b":1},"c":2,"a":3}')
        self.assertRepeated('{"":1,"":2}')

    def test_same_key_in_sibling_and_child_objects(self):
        self.assertAllowed('{"a":{"a":{"a":1}},"b":[{"a":1},{"a":2}],"c":{"a":1}}')
        self.assertAllowed({"messages": [{"role": "user", "content": "a"}, {"role": "user", "content": "b"}]})

    def test_text_inside_strings_is_not_structure(self):
        content = '{"cache_salt":1,"cache_salt":2} [ } " \\ \\" \n\t \u0456\u043c\'\u044f \U0001f600'
        for ensure_ascii in (True, False):
            body = {"cache_salt": content, "messages": [{"role": "user", "content": content}]}
            self.assertAllowed(json.dumps(body, ensure_ascii=ensure_ascii))
        self.assertAllowed('{"a":"\\\\","b":"\\"","c":"\\ud800","d":"\\/"}')

    def test_every_value_kind(self):
        self.assertAllowed(' \t\r\n{ "a" : [ 0 , -0 , 10 , 1.5 , -2e10 , 3E+2 , 4.0e-1 , true , false , null ] ,'
                           ' "b" : { } , "c" : [ ] , "d" : "" } \r\n')
        self.assertAllowed("{}")


class StrictTest(EnvoyTest):
    def test_invalid_json(self):
        for body in (
            "{", "}", "[]", '"a"', "1", "null", "not json", '{"a":1}x', '{"a":1}{}', '{"a":1},', '{"a":1,}', '{"a":[1,]}',
            '{,}', '{"a" 1}', '{"a":}', '{a:1}', "{'a':1}", '{"a":1 "b":2}', '{"a":[1}', '{"a":{]}', '{"a":"b}',
            '{"a":01}', '{"a":1.}', '{"a":.5}', '{"a":+1}', '{"a":1e}', '{"a":NaN}', '{"a":Infinity}', '{"a":-}',
            '{"a":True}', '{"a":nul}', '{"a":1}/**/', '{"a":"\x01"}', '{"a":"\n"}', '{"a":"\x00"}', '{"a":1}\x00',
            '{"a":"\\x"}', '{"a":"\\u12"}', '{"a":"\\u12g4"}', '{"a":"\\', '{"\\ud800":1}', '{"\\udc00":1}',
            '{"\\ud800\\u0041":1}', '{"a":1}\x0c', "   ",
        ):
            self.assertRefused(body, words="JSON object")

    def test_other_encodings_of_text(self):
        body = '{"cache_salt":1}'
        for data in (
            b"\xef\xbb\xbf" + body.encode(), body.encode("utf-16"), body.encode("utf-16-le"), body.encode("utf-16-be"),
            body.encode("utf-32"), b'{"\xff":1}', b'{"\xc1\xa3ache_salt":1}', b'{"\xed\xa0\x80":1}', b'{"\xd1":1}',
        ):
            self.assertRefused(data, words="JSON object")

    def test_bounded_depth(self):
        def nested(depth):
            return '{"a":' + "[" * (depth - 1) + "]" * (depth - 1) + "}"

        self.assertAllowed(nested(128))
        self.assertRefused(nested(129))
        self.assertRefused('{"a":' * 100_000 + "1" + "}" * 100_000)
        self.assertRefused("[" * MIB)

    def test_bounded_number_of_values(self):
        self.assertRefused('{"a":[' + "1," * 1_000_000 + "1]}")
        self.assertAllowed('{"a":[' + "1," * 900_000 + "1]}")

    def test_bounded_key_bytes(self):
        def keys(count):
            return "{%s}" % ",".join('"%061440d":1' % i for i in range(count))

        self.assertAllowed(keys(136))
        self.assertRefused(keys(137))
        self.assertRefused('{"a":[%s]}' % ",".join(keys(1) for _ in range(137)))

    def test_compressed_bodies(self):
        for value in ("gzip", "br", "zstd", "deflate", "GZIP", "identity, gzip", "gzip, identity", ""):
            self.assertRefused("{}", status=415, words="Compressed", headers={"Content-Encoding": value})
        self.assertAllowed("{}", headers={"Content-Encoding": "identity"})
        self.assertAllowed("{}", headers={"Content-Encoding": "Identity"})
        self.assertRefused(None, status=415, method="GET", headers={"Content-Encoding": "gzip"})

    def test_requests_without_a_body(self):
        for method in ("GET", "HEAD", "OPTIONS"):
            got, _ = send(self.address, None, method=method)
            self.assertEqual(got, 200, method)
        for method in ("POST", "PUT", "PATCH", "DELETE"):
            self.assertRefused(None, method=method)
        self.assertRefused(b"", method="POST")

    def test_every_method_with_a_body_is_checked(self):
        for method in ("GET", "PUT", "PATCH", "DELETE"):
            self.assertRefused('{"a":1,"a":2}', words="repeats a key", method=method,
                               headers={"Content-Length": "13"})

    def test_chunked_bodies(self):
        self.assertRefused(iter([b'{"cache_salt":1,"cache', b'_salt":2}']), words="repeats a key", chunked=True)
        self.assertAllowed(iter([b'{"cache_salt":', b"1}"]), chunked=True)


class WindowTest(EnvoyTest):
    def test_tokens_across_a_window_boundary(self):
        for token in ('"k\\u005f":"v\\"w\\\\x"', '"n":-12.5e+3', '"t":true', '"\U0001f600":"\\ud83d\\ude00"', '"o":{}'):
            for cut in range(1, len(token.encode())):
                raw = token.encode()
                head = b'{"pad":"'
                pad = WINDOW - len(head) - 2 - cut
                self.assertAllowed(head + b"a" * pad + b'",' + raw + b"}")

    def test_duplicate_across_a_window_boundary(self):
        self.assertRepeated(at_boundary('"cache_', 'salt":1,"cache_salt":2}'))
        self.assertRepeated(at_boundary('"cache_salt":1,', '"cache_salt":2}'))
        self.assertRefused(at_boundary('"a":1', "2x}"))


class LargeBodyTest(EnvoyTest):
    def timed(self, name, body, check):
        started = time.monotonic()
        check(body)
        print(f"\n{name}: {len(body) / MIB:.0f} MiB in {time.monotonic() - started:.2f} s", flush=True)

    def test_huge_base64_string(self):
        url = "data:image/png;base64," + "A" * (199 * MIB)
        part = {"type": "image_url", "image_url": {"url": url}}
        body = json.dumps({"model": "general", "messages": [{"role": "user", "content": [part]}]})
        self.timed("base64", body.encode(), self.assertAllowed)
        self.timed("base64 with a duplicate", (body[:-1] + ',"model":"code"}').encode(), self.assertRepeated)

    def test_many_long_keys_do_not_exhaust_memory(self):
        # Without a bound on key bytes the second such request got Envoy killed at its memory limit.
        body = ("{" + ",".join('"%0190d":1' % i for i in range(999_000)) + "}").encode()
        for _ in range(3):
            self.timed("long keys", body, self.assertRefused)
        self.assertAllowed("{}")

    def test_many_escapes(self):
        line = "x = \\\"\u0456\\\"\\n" + "a" * 20
        body = '{"content":"' + line * (50 * MIB // len(line.encode())) + '"}'
        self.timed("dense escapes", body.encode(), self.assertAllowed)
        body = json.dumps({"content": "\u0456" * (8 * MIB)})
        self.timed("unicode escapes", body.encode(), self.assertAllowed)


class MemoryTest(EnvoyTest):
    """No body may get Envoy killed at the memory limit of the gateway, however often it comes."""

    def assertSurvives(self, body, expected):
        for attempt in range(4):
            self.assertEqual(send(self.address, body)[0], expected, attempt)
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            for attempt in range(3):
                got = [status for status, _ in pool.map(send, [self.address] * 2, [body] * 2)]
                self.assertEqual(got, [expected] * 2, attempt)
        self.assertAllowed("{}")

    def test_many_long_keys(self):
        self.assertSurvives(keys_object(999_000, 190), 400)

    def test_large_string_and_many_short_keys(self):
        self.assertSurvives(with_large_string(keys_object(999_000, 7)), 400)

    def test_keys_are_counted_across_objects(self):
        def split(count):
            # Ten outer keys add to the inner ones.
            inner = keys_object((count - 10) // 10, 6)
            return b"{" + b",".join(b'"%d":' % i + inner for i in range(10)) + b"}"

        self.assertAllowed(split(MAX_KEYS))
        self.assertRefused(split(MAX_KEYS + 10), words="too many")
        self.assertRefused(keys_object(MAX_KEYS + 1, 6), words="too many")

    def test_heaviest_allowed_keys(self):
        # Both totals reached at once, beside a string as large as a body may be.
        self.assertSurvives(with_large_string(keys_object(MAX_KEYS - 1, 8 * MIB // MAX_KEYS)), 200)

    def test_heaviest_allowed_values(self):
        # Every value that is not a key: empty containers, then long distinct numbers.
        self.assertSurvives(b'{"a":[' + b",".join([b"{}"] * 999_000) + b"]}", 200)
        self.assertSurvives(b'{"a":[' + b",".join(b"1%0199d" % i for i in range(999_000)) + b"]}", 200)
        self.assertSurvives(b'{"a":[' + b",".join([b'{"a":0}'] * (MAX_KEYS - 1)) + b"]}", 200)


class ChainTest(EnvoyTest):
    @classmethod
    def setUpClass(cls):
        limits = yaml.safe_load((REPO / "apps/gateway/file-limits/values.yaml").read_text(encoding="utf-8"))
        cls.address = start_envoy(cls, SCRIPT.read_text(encoding="utf-8"), limits["fileLimits"]["lua"])

    def test_file_limits_still_apply_behind_the_check(self):
        image = {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}
        body = {"model": "general", "messages": [{"role": "user", "content": [image] * 51}]}
        got, text = send(self.address, json.dumps(body).encode())
        self.assertEqual((got, json.loads(text)["error"]["type"]), (413, "file_limit"), text)
        self.assertRepeated('{"model":"general","messages":[],"model":"code"}')
        self.assertAllowed({"model": "general", "messages": [{"role": "user", "content": "hi"}]})


class ChainMemoryTest(ChainTest):
    """The file limits filter behind the key check, under the same memory limit."""

    assertSurvives = MemoryTest.assertSurvives

    def chat(self, content):
        return {"model": "general", "messages": [{"role": "user", "content": content}]}

    def test_large_image(self):
        url = "data:image/png;base64," + "A" * (195 * MIB)
        content = [{"type": "text", "text": "hi"}, {"type": "image_url", "image_url": {"url": url}}]
        self.assertSurvives(json.dumps(self.chat(content)).encode(), 200)

    def test_large_file_and_text(self):
        data = "data:application/pdf;base64," + "A" * (100 * MIB)
        content = [{"type": "file", "file": {"filename": "a.pdf", "file_data": data}},
                   {"type": "text", "text": 'x = "y"\n' * (5 * MIB)}]
        self.assertSurvives(json.dumps(self.chat(content)).encode(), 200)

    def test_many_small_parts_and_messages(self):
        head = b'{"model":"general","messages":['
        self.assertSurvives(head + b'{"role":"user","content":[' + b",".join([b"{}"] * 900_000) + b"]}]}", 200)
        self.assertSurvives(head + b",".join([b'{"role":"user"}'] * 90_000) + b"]}", 200)


class FailClosedTest(unittest.TestCase):
    def test_an_error_inside_the_script_refuses_the_request(self):
        # Envoy continues a request whose script raises, so the script must catch every error itself.
        address = start_envoy(type(self), "string.find = nil\n" + SCRIPT.read_text(encoding="utf-8"))
        got, text = send(address, b'{"a":1}')
        self.assertEqual(got, 400, text)


if __name__ == "__main__":
    unittest.main()
