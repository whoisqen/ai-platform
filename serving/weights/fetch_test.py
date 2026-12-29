#!/usr/bin/env python3
"""Checks fetch.sh on small files with a server on 127.0.0.1, without external network."""

import hashlib
import http.server
import os
import pathlib
import re
import shutil
import subprocess
import tempfile
import threading
import unittest

SCRIPT = pathlib.Path(__file__).resolve().parent / "fetch.sh"
FILES = {"config.json": b'{"a": 1}\n', "sub/model.bin": bytes(range(256)) * 512}


def digest(data):
    return hashlib.sha256(data).hexdigest()


def sums(files):
    return "".join(f"{digest(data)}  {path}\n" for path, data in sorted(files.items()))


class Source(http.server.BaseHTTPRequestHandler):
    """Serves files from memory; supports Range and a broken transfer midway."""

    def do_GET(self):
        source = self.server
        path = self.path.lstrip("/")
        requested = self.headers.get("Range")
        source.requests.append((path, requested))
        data = source.files.get(path)
        if data is None:
            self.send_error(404)
            return
        start = 0
        match = re.fullmatch(r"bytes=(\d+)-", requested or "")
        if match and source.ranges:
            start = int(match.group(1))
            if start >= len(data):
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{len(data)}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{len(data) - 1}/{len(data)}")
        else:
            self.send_response(200)
        body = data[start:]
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if path in source.cut:
            source.cut.discard(path)
            body = body[: len(body) // 2]
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class FetchTest(unittest.TestCase):
    shell = ["sh"]

    def path(self):
        return os.environ["PATH"]

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = pathlib.Path(directory.name)
        self.target = self.root / "weights" / "example" / "0001"
        self.marker = self.target / ".verified"
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Source)
        self.server.files = dict(FILES)
        self.server.requests = []
        self.server.cut = set()
        self.server.ranges = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.sums = sums(FILES)

    def fetch(self, expected=None, attempts=1):
        listing = self.root / "SHA256SUMS"
        listing.write_text(self.sums, encoding="utf-8")
        env = {
            "PATH": self.path(),
            "SUMS_FILE": str(listing),
            "SUMS_SHA256": expected or digest(self.sums.encode()),
            "SOURCE_URL": f"http://127.0.0.1:{self.server.server_port}",
            "TARGET_DIR": str(self.target),
            "CURL_PROTO": "=http",
            "ATTEMPTS": str(attempts),
            "RETRY_DELAY": "0",
        }
        return subprocess.run(
            [*self.shell, str(SCRIPT)], env=env, capture_output=True, text=True, timeout=60
        )

    def assert_ok(self, result):
        self.assertEqual(result.returncode, 0, result.stderr)
        for path, data in FILES.items():
            self.assertEqual((self.target / path).read_bytes(), data, path)
        self.assertEqual(self.marker.read_text(), digest(self.sums.encode()) + "\n")
        self.assertEqual(list(self.target.rglob("*.part")), [])

    def assert_failed(self, result, message):
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(message, result.stderr)
        self.assertFalse(self.marker.exists())

    def test_correct_sums_download_files_and_mark_the_version(self):
        self.assert_ok(self.fetch())

    def test_wrong_sum_of_the_listing_downloads_nothing(self):
        self.assert_failed(self.fetch(expected="0" * 64), "SHA256SUMS")
        self.assertEqual(self.server.requests, [])

    def test_last_line_without_newline_is_not_skipped(self):
        self.sums = self.sums.rstrip("\n")
        self.assert_ok(self.fetch())

    def test_unsafe_or_malformed_listing_is_rejected(self):
        good = digest(b"x")
        for listing in (
            "",
            f"{good}  /etc/passwd\n",
            f"{good}  ../escape\n",
            f"{good}  sub/../../escape\n",
            f"{good}  ./config.json\n",
            f"{good}  .verified\n",
            f"{good}  model.part\n",
            f"{good}  a b\n",
            f"{good} config.json\n",
            "abc  config.json\n",
            f"{good}  config.json\n{good}  config.json\n",
        ):
            with self.subTest(listing=listing):
                self.sums = listing
                self.assert_failed(self.fetch(), "SHA256SUMS")
                self.assertEqual(self.server.requests, [])

    def test_corrupted_source_file_leaves_no_marker(self):
        self.server.files["sub/model.bin"] = b"corrupted"
        self.assert_failed(self.fetch(attempts=3), "sub/model.bin")
        self.assertFalse((self.target / "sub/model.bin").exists())
        self.assertEqual(list(self.target.rglob("*.part")), [])
        self.assertEqual([p for p, _ in self.server.requests].count("sub/model.bin"), 1)
        self.server.files = dict(FILES)
        self.assert_ok(self.fetch())

    def test_second_run_downloads_nothing(self):
        self.assert_ok(self.fetch())
        self.server.requests.clear()
        self.server.files = {}
        self.assert_ok(self.fetch())
        self.assertEqual(self.server.requests, [])

    def test_file_corrupted_after_marking_is_detected_and_downloaded_again(self):
        self.assert_ok(self.fetch())
        (self.target / "config.json").write_bytes(b"changed")
        source = self.server.files
        self.server.files = {}
        self.assert_failed(self.fetch(), "config.json")
        self.server.files = source
        self.assert_ok(self.fetch())

    def test_unlisted_file_removes_the_marker(self):
        self.assert_ok(self.fetch())
        (self.target / "extra.safetensors").write_bytes(b"x")
        self.assert_failed(self.fetch(), "extra.safetensors")

    def test_interrupted_download_is_resumed(self):
        self.server.cut.add("sub/model.bin")
        self.assert_failed(self.fetch(), "sub/model.bin")
        half = len(FILES["sub/model.bin"]) // 2
        self.assertEqual((self.target / "sub/model.bin.part").stat().st_size, half)
        self.server.requests.clear()
        self.assert_ok(self.fetch())
        self.assertIn(("sub/model.bin", f"bytes={half}-"), self.server.requests)

    def test_interrupted_download_is_retried_within_one_run(self):
        self.server.cut.add("sub/model.bin")
        self.assert_ok(self.fetch(attempts=2))

    def test_corrupted_partial_file_is_downloaded_from_scratch(self):
        size = len(FILES["sub/model.bin"])
        for length in (100, size, size + 10):
            with self.subTest(length=length):
                part = self.target / "sub/model.bin.part"
                (self.target / "sub/model.bin").unlink(missing_ok=True)
                part.parent.mkdir(parents=True, exist_ok=True)
                part.write_bytes(b"z" * length)
                self.assert_ok(self.fetch(attempts=2))

    def test_source_without_range_support_restarts_the_file(self):
        self.server.ranges = False
        part = self.target / "sub/model.bin.part"
        part.parent.mkdir(parents=True)
        part.write_bytes(FILES["sub/model.bin"][:100])
        self.assert_ok(self.fetch(attempts=2))


@unittest.skipUnless(os.path.exists("/usr/bin/busybox"), "busybox is missing")
class BusyboxFetchTest(FetchTest):
    """The same suite with ash and busybox utilities, curl from the host."""

    shell = ["/usr/bin/busybox", "sh"]

    def path(self):
        tools = self.root / "bin"
        tools.mkdir(exist_ok=True)
        for name in ("dirname", "find", "grep", "mkdir", "mv", "rm", "sed", "sha256sum", "sleep", "sort", "uniq"):
            if not (tools / name).exists():
                (tools / name).symlink_to("/usr/bin/busybox")
        if not (tools / "curl").exists():
            (tools / "curl").symlink_to(shutil.which("curl"))
        return str(tools)


if __name__ == "__main__":
    unittest.main()
