#!/usr/bin/env python3
"""Local stand-in for a transcription model: answers every upload with transcription.json."""

import pathlib
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

RECORDED = pathlib.Path(__file__).resolve().parent / "transcription.json"
MAX_BYTES = 128 << 20
BLOCK = 1 << 16


class Handler(BaseHTTPRequestHandler):
    timeout = 60

    def log_message(self, *args):
        pass

    def discard(self, length):
        """Reads and drops length bytes, so nothing of the recording is kept."""
        while length:
            block = self.rfile.read(min(length, BLOCK))
            if not block:
                raise ValueError("body ended early")
            length -= len(block)

    def drain(self):
        if "chunked" not in self.headers.get("Transfer-Encoding", "").lower():
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 <= length <= MAX_BYTES:
                raise ValueError("bad length")
            return self.discard(length)
        total = 0
        while True:
            size = int(self.rfile.readline(1024).split(b";")[0], 16)
            total += size
            if not 0 <= size <= MAX_BYTES or total > MAX_BYTES:
                raise ValueError("bad chunk")
            if size == 0:
                while self.rfile.readline(1024).strip():
                    pass
                return None
            self.discard(size)
            self.rfile.readline(1024)

    def do_POST(self):
        if self.path != "/v1/audio/transcriptions":
            self.send_error(404)
            return
        try:
            self.drain()
        except ValueError:
            self.send_error(400)
            return
        body = RECORDED.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def main():
    host, _, port = (sys.argv[1] if len(sys.argv) > 1 else "127.0.0.1:8080").rpartition(":")
    server = ThreadingHTTPServer((host, int(port)), Handler)
    print(server.server_port, flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
