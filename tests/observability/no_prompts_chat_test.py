#!/usr/bin/env python3
"""A control phrase sent through the department chat must not appear in logs or metrics (007 T012).

The live case needs AIP_LIVE=1, KUBECONFIG, AIP_CHAT_URL, AIP_CHAT_COOKIE and AIP_CHAT_TOKEN of a support employee.
"""

import json
import os
import pathlib
import sys
import time
import unittest
import urllib.parse
import uuid

HERE = pathlib.Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / "chat")]
sys.dont_write_bytecode = True

import chat_test  # noqa: E402
from no_prompts_test import PHRASE, collect, kubectl, leaks  # noqa: E402


def send_through_chat(call, phrase, assistant="support"):
    """Sends one message to a department assistant and waits for the whole answer."""
    preset = chat_test.SPECS[assistant]["preset"]
    status, _, text = call("/api/agents/chat/Platform", {
        "text": phrase, "endpoint": preset["endpoint"], "endpointType": "custom", "spec": assistant,
        "model": preset["model"], "conversationId": "new", "parentMessageId": "00000000-0000-0000-0000-000000000000",
    }, signed_in=True)
    assert status == 200, f"the chat refused the message: {status}"
    stream = urllib.parse.quote(json.loads(text)["streamId"], safe="")
    status, _, events = call(f"/api/agents/chat/stream/{stream}", signed_in=True)
    assert status == 200 and chat_test.answer_model(events), "the chat sent no final answer"


def fake_chat(statuses=(200, 200), final=True, seen=None):
    def call(path, body=None, signed_in=False):
        if seen is not None:
            seen.append((path, body, signed_in))
        if body is not None:
            return statuses[0], {}, json.dumps({"streamId": "a/b"})
        event = {"final": True, "responseMessage": {"model": "m"}} if final else {"created": True}
        return statuses[1], {}, f"data: {json.dumps(event)}\n"

    return call


class SendTest(unittest.TestCase):
    def test_the_phrase_is_sent_signed_in_and_the_answer_is_read(self):
        seen = []
        send_through_chat(fake_chat(seen=seen), PHRASE)
        (path, body, signed_in), (stream, _, _) = seen
        self.assertEqual((path, body["text"], signed_in), ("/api/agents/chat/Platform", PHRASE, True))
        self.assertEqual(stream, "/api/agents/chat/stream/a%2Fb")

    def test_a_refused_or_unfinished_answer_is_not_a_pass(self):
        for chat in (fake_chat(statuses=(401, 200)), fake_chat(statuses=(200, 404)), fake_chat(final=False)):
            with self.assertRaises(AssertionError):
                send_through_chat(chat, PHRASE)


@unittest.skipUnless(os.environ.get("AIP_LIVE") == "1" and os.environ.get("AIP_CHAT_TOKEN"),
                     "needs a running chat: set AIP_LIVE=1, AIP_CHAT_URL, AIP_CHAT_COOKIE and AIP_CHAT_TOKEN")
class LiveTest(unittest.TestCase):
    def test_a_phrase_sent_through_the_chat_is_not_in_logs_or_metrics(self):
        phrase = f"{PHRASE} {uuid.uuid4().hex}"
        send_through_chat(chat_test.call, phrase)
        # Logs and scrapes lag behind the request.
        time.sleep(float(os.environ.get("AIP_PROMPT_WAIT", "60")))
        self.assertEqual(leaks(collect(kubectl), phrase), [])


if __name__ == "__main__":
    unittest.main()
