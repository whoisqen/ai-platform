#!/usr/bin/env python3
"""Department chat (007 T005): login, assistant, model name in the answer and every row of contracts/file-limits.md.

Offline cases read apps/librechat, apps/gateway and assistants/. A skip starting with NOT ENFORCED or an expected
failure is a requirement nobody meets yet. Live cases need AIP_LIVE=1, AIP_CHAT_URL and AIP_CHAT_ISSUER; the signed-in
ones also need AIP_CHAT_COOKIE and AIP_CHAT_TOKEN of a support employee taken from a browser session.
"""

import http.client
import json
import os
import pathlib
import re
import subprocess
import sys
import unittest
import urllib.error
import urllib.parse
import urllib.request

import yaml

REPO = pathlib.Path(__file__).resolve().parents[2]
APP = REPO / "apps" / "librechat"
CONTRACT = REPO / "specs/007-assistants-knowledge/contracts/file-limits.md"
GATEWAY_LIMITS = "apps/gateway/file-limits/values.yaml"
LIVE = os.environ.get("AIP_LIVE") == "1"
MB = 1 << 20


def load(path):
    return yaml.safe_load((REPO / path).read_text(encoding="utf-8"))


CONFIG = load("apps/librechat/config.yaml")["librechat"]
SPECS = {s["name"]: s for s in load("apps/librechat/assistants.yaml")["librechat"]["modelSpecs"]["list"]}
FILES = CONFIG["fileConfig"]


def numbers(text):
    """Numbers of a contract cell; "400 000" is one number."""
    return [int(re.sub(r"\s", "", n)) for n in re.findall(r"\d+(?:[ \u00a0]\d{3})*", text)]


def rows():
    table = [line for line in CONTRACT.read_text(encoding="utf-8").splitlines() if line.startswith("|")]
    return [numbers(line.split("|")[2]) for line in table[2:]]


def accepts(mime):
    return any(re.search(p, mime) for p in FILES["endpoints"]["default"]["supportedMimeTypes"])


def gateway_filter():
    return load(GATEWAY_LIMITS)["fileLimits"]["lua"]


def loads_file_limits(application):
    """Whether an Argo CD application of the gateway chart lists the file limits among its value files."""
    source = ((application or {}).get("spec") or {}).get("source") or {}
    files = (source.get("helm") or {}).get("valueFiles") or []
    # Value files are relative to the chart directory.
    return source.get("path") == "apps/gateway/chart" and "../file-limits/values.yaml" in files


def gateway_filter_enabled():
    return any(loads_file_limits(document) for path in (REPO / "clusters").glob("*/apps/*.yaml")
               for document in yaml.safe_load_all(path.read_text(encoding="utf-8")))


class GatewayFilterTest(unittest.TestCase):
    def test_only_a_gateway_value_file_loads_the_filter(self):
        def application(*files):
            return {"spec": {"source": {"path": "apps/gateway/chart", "helm": {"valueFiles": list(files)}}}}

        self.assertTrue(loads_file_limits(application("values.yaml", "../file-limits/values.yaml")))
        self.assertFalse(loads_file_limits(application("values.yaml", "../routes.yaml")))
        self.assertFalse(loads_file_limits(None))

    def test_every_profile_loads_the_filter(self):
        for path in sorted((REPO / "clusters").glob("*/apps/gateway.yaml")):
            with self.subTest(profile=path.parts[-3]):
                self.assertTrue(loads_file_limits(yaml.safe_load(path.read_text(encoding="utf-8"))))


class LoginTest(unittest.TestCase):
    def test_only_the_platform_identity_provider(self):
        self.assertEqual(CONFIG["registration"]["socialLogins"], ["openid"])
        deployment = (APP / "chart/templates/librechat.yaml").read_text(encoding="utf-8")
        for name, value in (("ALLOW_EMAIL_LOGIN", "false"), ("ALLOW_REGISTRATION", "false"), ("OPENID_USE_PKCE", "true")):
            self.assertIn(f'{{name: {name}, value: "{value}"}}', deployment)


class AssistantTest(unittest.TestCase):
    def test_the_employee_cannot_choose_a_model(self):
        self.assertIs(CONFIG["interface"]["modelSelect"], False)
        self.assertIs(CONFIG["modelSpecs"]["enforce"], True)

    def test_each_department_has_an_assistant(self):
        for folder in (REPO / "assistants").iterdir():
            if (folder / "assistant.json").is_file():
                described = json.loads((folder / "assistant.json").read_text(encoding="utf-8"))
                self.assertEqual(SPECS[folder.name]["label"], described["title"])

    @unittest.expectedFailure
    def test_the_department_selects_the_assistant(self):
        # US1 scenario 1 is not met: model specs carry no group restriction, so everyone sees all of them.
        self.assertTrue(all(spec.get("groups") for spec in SPECS.values()), "model specs have no groups")


class ModelNameTest(unittest.TestCase):
    def test_every_assistant_names_a_model_of_the_chat_endpoint(self):
        (endpoint,) = CONFIG["endpoints"]["custom"]
        for name, spec in SPECS.items():
            described = json.loads((REPO / "assistants" / name / "assistant.json").read_text(encoding="utf-8"))
            self.assertEqual(spec["preset"]["model"], described["model"], name)
            self.assertEqual(spec["preset"]["endpoint"], endpoint["name"], name)
            self.assertIn(spec["preset"]["model"], endpoint["models"]["default"], name)
        self.assertIs(endpoint["models"]["fetch"], False)


class FileLimitTest(unittest.TestCase):
    """One method or group per row, in the order of the contract table; expected numbers come from the contract."""

    def test_the_contract_has_the_rows_checked_here(self):
        self.assertEqual(rows(), [[10, 100, 128], [400000], [50], [100], [100], [1, 100, 5], []])
        self.assertEqual(numbers(CONTRACT.read_text(encoding="utf-8").split("\n## ")[1]), [500, 2000])

    def test_row1_any_files_count_and_sizes(self):
        count, each, together = rows()[0]
        self.assertEqual(FILES["serverFileSizeLimit"], each)
        for name, limits in FILES["endpoints"].items():
            self.assertEqual((limits["fileLimit"], limits["fileSizeLimit"], limits["totalSizeLimit"]),
                             (count, each, together), name)

    def test_row2_text_is_cut_per_file(self):
        (characters,) = rows()[1]
        # LibreChat counts tokens, about four characters each.
        self.assertEqual(FILES["fileTokenLimit"] * 4, characters)

    def test_row2_text_of_all_documents_together(self):
        self.skipTest("NOT ENFORCED: 400 000 characters of all documents together; fileTokenLimit cuts each file alone")

    def test_row2_oversized_document_goes_to_search(self):
        self.skipTest("NOT ENFORCED: the chat does not add a document to search (007 T017)")

    def test_row3_scans_and_images_gateway_setting(self):
        (images,) = rows()[2]
        self.assertIn(f"MAX_IMAGES, MAX_VIDEOS, MAX_DEPTH = {images}, ", gateway_filter())

    def test_row3_scans_and_images_enforced(self):
        if not gateway_filter_enabled():
            self.skipTest("NOT ENFORCED: no profile loads the gateway filter")

    def test_row3_pdf_pages(self):
        self.skipTest("NOT ENFORCED: pages inside a PDF are not counted")

    def test_row4_spreadsheet_size(self):
        (size,) = rows()[3]
        self.assertTrue(accepts("text/csv"))
        self.assertTrue(accepts("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"))
        self.assertEqual(FILES["endpoints"]["default"]["fileSizeLimit"], size)

    def test_row4_totals_are_computed_by_code(self):
        self.skipTest("NOT ENFORCED: nothing hands an attached table to read_table of the calc server")

    def test_row5_audio_size(self):
        (size,) = rows()[4]
        self.assertTrue(accepts("audio/mpeg"))
        self.assertEqual(FILES["endpoints"]["default"]["fileSizeLimit"], size)

    def test_row5_audio_is_split(self):
        self.skipTest("NOT ENFORCED: nothing splits a recording")

    def test_row6_video_size_and_count_setting(self):
        count, size, _ = rows()[5]
        self.assertTrue(accepts("video/mp4"))
        self.assertEqual(FILES["endpoints"]["default"]["fileSizeLimit"], size)
        self.assertIn(f"MAX_IMAGES, MAX_VIDEOS, MAX_DEPTH = 50, {count}, ", gateway_filter())

    def test_row6_video_count_enforced(self):
        if not gateway_filter_enabled():
            self.skipTest("NOT ENFORCED: no profile loads the gateway filter")

    def test_row6_video_duration(self):
        self.skipTest("NOT ENFORCED: nothing measures the duration of a video or offers an excerpt")

    def test_row7_archives_and_executables_are_refused(self):
        for mime in ("application/zip", "application/gzip", "application/x-tar", "application/x-7z-compressed",
                     "application/vnd.rar", "application/java-archive", "application/x-msdownload",
                     "application/x-executable", "application/x-sharedlib", "application/octet-stream", "text/x-shellscript"):
            self.assertFalse(accepts(mime), mime)
        self.assertIn("Archives and executables are not accepted.", gateway_filter())

    def test_knowledge_base_size(self):
        size = numbers(CONTRACT.read_text(encoding="utf-8").split("\n## ")[1])[0]
        source = (REPO / "apps/indexer/internal/connectors/connectors.go").read_text(encoding="utf-8")
        self.assertIn(f"DefaultMaxBytes = {size} << 20", source)

    def test_knowledge_base_page_limit(self):
        self.skipTest("NOT ENFORCED: the indexer does not count pages (2 000)")

    def test_knowledge_base_owner_is_told_about_a_refused_document(self):
        self.skipTest("NOT ENFORCED: no notification to the owner of a section")


class AudioTest(unittest.TestCase):
    """007 T010: apps/librechat/audio.yaml, a values overlay with keys of LibreChat v0.8.7."""

    @classmethod
    def setUpClass(cls):
        cls.overlay = load("apps/librechat/audio.yaml")["librechat"]

    def test_one_transcription_provider_with_known_keys(self):
        stt = self.overlay["speech"]["stt"]
        self.assertEqual(list(stt), ["openai"])
        self.assertEqual(sorted(stt["openai"]), ["apiKey", "model", "url"])
        self.assertEqual(self.overlay["speech"]["speechTab"]["speechToText"], {"engineSTT": "openai"})

    def test_audio_stays_inside_the_cluster_and_no_key_is_written(self):
        stt = self.overlay["speech"]["stt"]["openai"]
        self.assertEqual(urllib.parse.urlsplit(stt["url"]).hostname, "librechat-stt")
        self.assertEqual(stt["apiKey"], "none")

    def test_overlay_does_not_replace_chat_settings(self):
        self.assertEqual(set(self.overlay["interface"]) & set(CONFIG["interface"]), set())
        self.assertNotIn("speech", CONFIG)

    def test_the_employee_confirms_the_consent_of_participants(self):
        terms = self.overlay["interface"]["termsOfService"]
        self.assertIs(terms["modalAcceptance"], True)
        self.assertIn("consent of every participant", terms["modalContent"])

    def test_consent_is_recorded_per_recording(self):
        self.skipTest("NOT ENFORCED: LibreChat v0.8.7 has one acceptance per user, none per recording or participant")

    def test_attached_recordings_are_deleted(self):
        self.skipTest("NOT ENFORCED: only dictation and attach-as-text delete the recording; other attachments are kept")

    def test_local_answers_with_the_recorded_response(self):
        recorded = json.loads((APP / "chart/files/transcription.json").read_text(encoding="utf-8"))
        self.assertTrue(recorded["text"].strip())
        server = subprocess.Popen([sys.executable, "-I", "-B", str(APP / "chart/files/stt_recorded.py"), "127.0.0.1:0"],
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8")
        self.addCleanup(server.communicate, timeout=10)
        self.addCleanup(server.kill)
        port = int(server.stdout.readline())
        audio = b"audio-canary-91c4" * 5000
        # LibreChat streams the multipart body, so it arrives either chunked or with a length.
        for body, chunked in ((iter([audio[:100], audio[100:]]), True), (audio, False)):
            connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
            connection.request("POST", "/v1/audio/transcriptions", body=body, encode_chunked=chunked,
                               headers={"Content-Type": "multipart/form-data; boundary=x",
                                        **({"Transfer-Encoding": "chunked"} if chunked else {})})
            response = connection.getresponse()
            self.assertEqual(response.status, 200)
            self.assertEqual(json.loads(response.read()), recorded)
            connection.close()
        server.kill()
        out, log = server.communicate(timeout=10)
        self.assertNotIn("canary", out + log)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def call(path, body=None, signed_in=False):
    """Returns status, headers and text of one request to the running chat."""
    # LibreChat refuses requests that do not look like a browser.
    headers = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) Gecko/20100101 Firefox/140.0"}
    if signed_in:
        headers.update({"Cookie": os.environ["AIP_CHAT_COOKIE"], "Authorization": "Bearer " + os.environ["AIP_CHAT_TOKEN"]})
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(os.environ["AIP_CHAT_URL"].rstrip("/") + path, data=data, headers=headers)
    try:
        with urllib.request.build_opener(NoRedirect).open(request, timeout=300) as response:
            return response.status, response.headers, response.read().decode()
    except urllib.error.HTTPError as error:
        return error.code, error.headers, error.read().decode()


def answer_model(stream):
    """The model of the final message of the answer stream, or None."""
    for line in stream.splitlines():
        if line.startswith("data:"):
            event = json.loads(line[5:])
            if event.get("final"):
                return event.get("responseMessage", {}).get("model")
    return None


class AnswerStreamTest(unittest.TestCase):
    def test_model_name_is_read_from_the_final_event(self):
        stream = 'event: message\ndata: {"created": true}\n\ndata: {"final": true, "responseMessage": {"model": "m"}}\n\n'
        self.assertEqual(answer_model(stream), "m")
        self.assertIsNone(answer_model('data: {"created": true}\n'))


@unittest.skipUnless(LIVE, "needs a running chat: set AIP_LIVE=1")
class LiveLoginTest(unittest.TestCase):
    def test_login_goes_to_the_issuer_and_passwords_are_off(self):
        status, _, text = call("/api/config")
        self.assertEqual(status, 200)
        startup = json.loads(text)
        self.assertIs(startup["openidLoginEnabled"], True)
        self.assertIs(startup["emailLoginEnabled"], False)
        status, headers, _ = call("/oauth/openid")
        self.assertEqual(status, 302)
        self.assertTrue(headers["Location"].startswith(os.environ["AIP_CHAT_ISSUER"]))

    def test_an_anonymous_message_is_refused(self):
        status, _, _ = call("/api/agents/chat/Platform", {"text": "hello"})
        self.assertEqual(status, 401)


@unittest.skipUnless(LIVE and os.environ.get("AIP_CHAT_TOKEN"), "needs AIP_LIVE=1 and a signed-in support employee")
class LiveAssistantTest(unittest.TestCase):
    def listed(self):
        status, _, text = call("/api/config", signed_in=True)
        self.assertEqual(status, 200)
        return [s["name"] for s in json.loads(text)["modelSpecs"]["list"]]

    def test_the_department_assistant_is_offered(self):
        self.assertIn("support", self.listed())

    @unittest.expectedFailure
    def test_other_departments_are_hidden(self):
        self.assertEqual(self.listed(), ["support"])

    def test_the_answer_names_the_model(self):
        preset = SPECS["support"]["preset"]
        status, _, text = call("/api/agents/chat/Platform", {
            "text": SPECS["support"]["conversation_starters"][0], "endpoint": preset["endpoint"],
            "endpointType": "custom", "spec": "support", "model": preset["model"], "conversationId": "new",
            "parentMessageId": "00000000-0000-0000-0000-000000000000",
        }, signed_in=True)
        self.assertEqual(status, 200, text)
        stream = urllib.parse.quote(json.loads(text)["streamId"], safe="")
        status, _, events = call(f"/api/agents/chat/stream/{stream}", signed_in=True)
        self.assertEqual(status, 200)
        self.assertEqual(answer_model(events), preset["model"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
