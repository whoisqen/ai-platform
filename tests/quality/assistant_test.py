#!/usr/bin/env python3
"""Checks the client of the assistant path and the judge call against a local fake server."""

import http.server
import json
import os
import pathlib
import tempfile
import threading
import traceback
import unittest
from unittest import mock

import yaml

import assistant
import run

ROOT = pathlib.Path(__file__).resolve().parents[2]
AUTOMATION = ROOT / "platform" / "automation"
SECRET = "tok-support-secret"
DOCUMENT = "Synthetic document text 30 minutes"
PROMPT = "Answer from the documents.\n\nHow fast is the first reply?"
FRAGMENT = {"text": DOCUMENT, "source": "docs", "path": "support/ticket-priorities.md", "date": "2026-01-01"}
FOUND = {"jsonrpc": "2.0", "id": 1, "result": {"structuredContent": {"mode": "hybrid", "fragments": [FRAGMENT]}}}


# the fake server puts the requested model name in place of this, as a server answering for itself would
ECHO = "echo"


def completion(content, model=ECHO):
    reply = {"choices": [{"message": {"role": "assistant", "content": content}}]}
    return reply if model is None else {**reply, "model": model}


class Handler(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.requests.append((self.path, dict(self.headers), body))
        status, kind, reply, headers = self.server.replies[self.path]
        reply = reply.replace(b'"model": "echo"', b'"model": ' + json.dumps(body.get("model")).encode())
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(reply)))
        for name, value in headers.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(reply)

    def log_message(self, *args):
        pass


class FakeServer(unittest.TestCase):
    def setUp(self):
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.requests, self.server.replies = [], {}
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        url = f"http://127.0.0.1:{self.server.server_port}"
        env = {
            "GATEWAY_URL": f"{url}/gateway", "SEARCH_URL": f"{url}/search", "JUDGE_URL": f"{url}/judge",
            "CHANGE": "model", "JUDGE_MODEL": "judge-model", "CURRENT_MODEL": "old-model", "CANDIDATE_MODEL": "new-model",
            "CURRENT_PROMPT": "p1", "CANDIDATE_PROMPT": "p1", "CURRENT_INDEX": "i1", "CANDIDATE_INDEX": "i1",
            "TOKEN_SUPPORT": f"{SECRET}\n",
        }
        patch = mock.patch.dict("os.environ", env, clear=True)
        patch.start()
        self.addCleanup(patch.stop)
        self.reply("/search", FOUND)
        self.reply("/gateway/v1/chat/completions", completion("In 30 minutes."))
        self.reply("/judge/v1/chat/completions", completion("verdict"))

    def reply(self, path, data, status=200, kind="application/json", headers=None):
        raw = data if isinstance(data, bytes) else json.dumps(data).encode()
        self.server.replies[path] = (status, kind, raw, headers or {})

    def failure(self, call):
        with self.assertRaises(assistant.AssistantError) as caught:
            call()
        text = "".join(traceback.format_exception(caught.exception))
        self.assertNotIn(SECRET, text)
        self.assertNotIn(DOCUMENT, text)
        return str(caught.exception)


class AssistantTest(FakeServer):
    def ask_current(self, search=True, role="support"):
        return assistant.current(role, "kn-1", PROMPT, search)

    def test_knowledge_question_goes_through_search_and_model(self):
        answer, sources, passages, latency = self.ask_current()
        self.assertEqual((answer, sources, passages), ("In 30 minutes.", ["support/ticket-priorities.md"], [DOCUMENT]))
        self.assertIsInstance(latency, int)
        (search, model) = self.server.requests
        self.assertEqual(search[0], "/search")
        self.assertEqual(search[1]["Authorization"], f"Bearer {SECRET}")
        self.assertIn("text/event-stream", search[1]["Accept"])
        self.assertEqual(search[2]["method"], "tools/call")
        self.assertEqual(search[2]["params"], {"name": "search_docs", "arguments": {"query": "How fast is the first reply?"}})
        self.assertEqual(model[1]["Authorization"], f"Bearer {SECRET}")
        self.assertEqual((model[2]["model"], model[2]["temperature"]), ("old-model", 0))
        sent = model[2]["messages"][-1]["content"]
        self.assertIn(PROMPT, sent)
        self.assertIn(DOCUMENT, sent)
        self.assertNotIn(DOCUMENT, model[2]["messages"][0]["content"])

    def test_an_event_stream_reply_and_text_content_are_read(self):
        result = {"content": [{"type": "text", "text": json.dumps(FOUND["result"]["structuredContent"])}]}
        note = {"jsonrpc": "2.0", "method": "notifications/message", "params": {}}
        events = "".join(f"event: message\ndata: {json.dumps(m)}\n\n" for m in (note, {"jsonrpc": "2.0", "id": 1, "result": result}))
        self.reply("/search", events.encode(), kind="text/event-stream")
        self.assertEqual(self.ask_current()[1], ["support/ticket-priorities.md"])

    def test_a_degraded_or_empty_search_ends_the_run(self):
        # Either one lowers the current baseline, which would hide a worse candidate.
        for mode, fragments in (("keywords", [FRAGMENT]), (None, [FRAGMENT]), ("hybrid", [])):
            with self.subTest(mode=mode, fragments=len(fragments)):
                self.server.requests.clear()
                data = {"fragments": fragments, **({"mode": mode} if mode else {})}
                self.reply("/search", {"jsonrpc": "2.0", "id": 1, "result": {"structuredContent": data}})
                self.assertIn("search:", self.failure(self.ask_current))
                self.assertEqual([r[0] for r in self.server.requests], ["/search"])

    def test_no_search_for_a_task_and_no_token_needed_without_one(self):
        answer, sources, passages, _ = self.ask_current(search=False, role="development")
        self.assertEqual((answer, sources, passages), ("In 30 minutes.", [], []))
        ((path, headers, body),) = self.server.requests
        self.assertEqual(path, "/gateway/v1/chat/completions")
        self.assertNotIn("Authorization", headers)
        self.assertEqual(body["messages"], [{"role": "user", "content": PROMPT}])

    def test_candidate_varies_only_the_model(self):
        assistant.candidate("support", "kn-1", PROMPT, True)
        self.assertEqual(self.server.requests[-1][2]["model"], "new-model")

    def test_candidate_refuses_anything_but_a_model_change(self):
        cases = (("CHANGE", "prompt"), ("CHANGE", "search"), ("CHANGE", ""), ("CANDIDATE_PROMPT", "p2"),
                 ("CANDIDATE_INDEX", "i2"), ("CANDIDATE_MODEL", "old-model"))
        for name, value in cases:
            with self.subTest(name=name, value=value), mock.patch.dict("os.environ", {name: value}):
                self.failure(lambda: assistant.candidate("support", "kn-1", PROMPT, True))
        self.assertEqual(self.server.requests, [])

    def test_an_answer_of_another_model_ends_the_run(self):
        # The gateway falls back to another pool without an error, so the run would grade the wrong model.
        for served in ("qwen-shared", None, 7):
            with self.subTest(served=served):
                self.reply("/gateway/v1/chat/completions", completion("In 30 minutes.", model=served))
                self.assertIn("another model", self.failure(self.ask_current))

    def test_a_client_model_name_is_checked_against_the_server_behind_it(self):
        self.reply("/gateway/v1/chat/completions", completion("In 30 minutes.", model="deepseek"))
        with mock.patch.dict("os.environ", {"CURRENT_SERVED_MODEL": "deepseek"}):
            self.assertEqual(self.ask_current()[0], "In 30 minutes.")
        with mock.patch.dict("os.environ", {"CURRENT_SERVED_MODEL": "deepseek", "CANDIDATE_SERVED_MODEL": "deepseek"}):
            self.assertIn("current model", self.failure(lambda: assistant.candidate("support", "kn-1", PROMPT, True)))

    def test_the_judge_must_answer_as_the_pinned_model(self):
        self.reply("/judge/v1/chat/completions", completion("verdict", model="new-model"))
        self.assertIn("another model", self.failure(lambda: assistant.ask([{"role": "user", "content": "grade"}])))

    def test_search_needs_the_token_of_the_role(self):
        self.assertIn("TOKEN_SALES", self.failure(lambda: self.ask_current(role="sales")))
        self.assertEqual(self.server.requests, [])

    def test_missing_settings_are_named(self):
        for name in ("GATEWAY_URL", "SEARCH_URL", "CURRENT_MODEL"):
            with self.subTest(name), mock.patch.dict("os.environ", {name: ""}):
                self.assertIn(name, self.failure(self.ask_current))

    def test_redirects_are_not_followed(self):
        for path in ("/search", "/gateway/v1/chat/completions"):
            with self.subTest(path):
                self.server.requests.clear()
                self.reply("/search", FOUND)
                self.reply(path, b"", status=307, headers={"Location": "/judge/v1/chat/completions"})
                self.assertIn("307", self.failure(self.ask_current))
                self.assertNotIn("/judge/v1/chat/completions", [r[0] for r in self.server.requests])

    def test_bad_replies_are_errors_without_their_text(self):
        bad = (
            ("/search", DOCUMENT.encode()),
            ("/search", {"jsonrpc": "2.0", "id": 1, "error": {"code": 1, "message": DOCUMENT}}),
            ("/search", {"jsonrpc": "2.0", "id": 1, "result": {"isError": True, "content": [{"type": "text", "text": DOCUMENT}]}}),
            ("/search", {"jsonrpc": "2.0", "id": 1, "result": {"structuredContent": {"fragments": [{"text": DOCUMENT}]}}}),
            ("/gateway/v1/chat/completions", {"error": DOCUMENT}),
            ("/gateway/v1/chat/completions", completion(None)),
        )
        for path, data in bad:
            with self.subTest(path=path, data=data):
                self.reply("/search", FOUND)
                self.reply(path, data)
                self.failure(self.ask_current)
        self.reply("/search", {"error": DOCUMENT}, status=401)
        self.assertIn("401", self.failure(self.ask_current))

    def test_a_token_that_breaks_the_header_is_not_quoted(self):
        with mock.patch.dict("os.environ", {"TOKEN_SUPPORT": f"{SECRET}\r\nX: y"}):
            self.failure(self.ask_current)

    def test_the_judge_uses_its_own_url_and_model(self):
        conversation = [{"role": "user", "content": "grade"}]
        self.assertEqual(assistant.ask(conversation), "verdict")
        ((path, headers, body),) = self.server.requests
        self.assertEqual(path, "/judge/v1/chat/completions")
        self.assertNotIn("Authorization", headers)
        self.assertEqual(body, {"model": "judge-model", "messages": conversation, "temperature": 0})


class InstructionsTest(FakeServer):
    """A prompt change: only the instructions differ, and both sides prove which ones they send."""

    def setUp(self):
        super().setUp()
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        for side, text in (("current", "Old instructions."), ("candidate", "New instructions.")):
            target = pathlib.Path(directory.name) / side / "support" / "instructions.md"
            target.parent.mkdir(parents=True)
            target.write_text(text, encoding="utf-8")
            os.environ[f"{side.upper()}_INSTRUCTIONS"] = str(target.parents[1])
            os.environ[f"{side.upper()}_PROMPT"] = assistant.instructions_version(target.parents[1])
        os.environ.update(CHANGE="prompt", CANDIDATE_MODEL="old-model")

    def test_each_side_sends_its_own_instructions(self):
        for client, text in ((assistant.current, "Old instructions."), (assistant.candidate, "New instructions.")):
            client("support", "q", PROMPT, True)
            system = self.server.requests[-1][2]["messages"][0]
            self.assertEqual(system["role"], "system")
            self.assertTrue(system["content"].startswith(text), system["content"])
            self.assertIn(assistant.DATA_RULE, system["content"])
        assistant.candidate("development", "q", "a task", False)
        self.assertEqual([m["role"] for m in self.server.requests[-1][2]["messages"]], ["user"])

    def refused(self, **env):
        with mock.patch.dict(os.environ, env):
            message = self.failure(lambda: assistant.candidate("support", "q", PROMPT, True))
        self.assertEqual(self.server.requests, [])
        return message

    def test_a_path_is_never_compared_with_itself(self):
        current = os.environ["CURRENT_INSTRUCTIONS"]
        same = os.environ["CURRENT_PROMPT"]
        self.refused(CANDIDATE_INSTRUCTIONS=current, CANDIDATE_PROMPT=same)
        # a version that does not belong to the instructions that are sent
        self.refused(CANDIDATE_INSTRUCTIONS=current)
        self.refused(CANDIDATE_INSTRUCTIONS="")
        self.refused(CANDIDATE_MODEL="new-model")
        self.refused(CANDIDATE_INDEX="i2")
        self.refused(CANDIDATE_GATEWAY_URL="http://127.0.0.1:1")
        self.refused(CANDIDATE_BODY="{}")

    def test_a_model_change_keeps_the_instructions(self):
        env = {"CHANGE": "model", "CANDIDATE_MODEL": "new-model", "CANDIDATE_PROMPT": os.environ["CURRENT_PROMPT"]}
        self.refused(**env)
        self.refused(**env, CANDIDATE_INSTRUCTIONS="")

    def test_a_candidate_url_gets_the_extra_settings_and_no_token(self):
        url = os.environ["GATEWAY_URL"].removesuffix("/gateway")
        self.reply("/direct/v1/chat/completions", completion("In 30 minutes."))
        env = {"CHANGE": "model", "CANDIDATE_MODEL": "new-model", "CANDIDATE_PROMPT": os.environ["CURRENT_PROMPT"],
               "CANDIDATE_INSTRUCTIONS": os.environ["CURRENT_INSTRUCTIONS"], "CANDIDATE_GATEWAY_URL": f"{url}/direct",
               "CANDIDATE_BODY": '{"chat_template_kwargs": {"enable_thinking": false}, "model": "old-model"}'}
        with mock.patch.dict(os.environ, env):
            assistant.candidate("support", "q", PROMPT, True)
        path, headers, body = self.server.requests[-1]
        self.assertEqual(path, "/direct/v1/chat/completions")
        self.assertNotIn("Authorization", headers)
        self.assertEqual((body["model"], body["chat_template_kwargs"]), ("new-model", {"enable_thinking": False}))


class AssistantWiringTest(unittest.TestCase):
    def test_workflows_default_to_this_client(self):
        expected = {"client": "assistant:current", "candidate-client": "assistant:candidate", "judge": "assistant:ask"}
        for directory in ("model-tests", "model-release"):
            text = (AUTOMATION / directory / "workflow.yaml").read_text(encoding="utf-8")
            (template,) = [d for d in yaml.safe_load_all(text) if d["kind"] == "WorkflowTemplate"]
            values = {p["name"]: p.get("value") for p in template["spec"]["arguments"]["parameters"]}
            self.assertEqual({name: values[name] for name in expected}, expected, directory)
        for name in expected.values():
            self.assertTrue(callable(run.function(name)))

    def test_the_settings_secret_is_optional_and_search_is_reachable(self):
        text = (AUTOMATION / "model-tests" / "workflow.yaml").read_text(encoding="utf-8")
        (template,) = [d for d in yaml.safe_load_all(text) if d["kind"] == "WorkflowTemplate"]
        script = template["spec"]["templates"][0]["script"]
        self.assertEqual(script["envFrom"], [{"secretRef": {"name": "model-tests-assistant", "optional": True}}])
        policies = yaml.safe_load_all((AUTOMATION / "model-tests" / "network-policy.yaml").read_text(encoding="utf-8"))
        (policy,) = [d for d in policies if d["kind"] == "NetworkPolicy" and d["metadata"]["name"] == "model-tests"]
        self.assertIn({
            "to": [{"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "mcp"}},
                    "podSelector": {"matchLabels": {"app.kubernetes.io/name": "mcp-search"}}}],
            "ports": [{"protocol": "TCP", "port": 8080}],
        }, policy["spec"]["egress"])


if __name__ == "__main__":
    unittest.main()
