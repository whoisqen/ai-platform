"""Fake model server of the runtime test: echoes bodies, streams slowly and records cancellations; also serves the JWKS."""

import http.server
import json
import select
import socket
import socketserver
import time

EVENTS = []


def completion(content, stream=False):
    choice = {"index": 0, "finish_reason": None if stream else "stop"}
    choice["delta" if stream else "message"] = {"role": "assistant", "content": content}
    kind = "chat.completion.chunk" if stream else "chat.completion"
    return json.dumps({"id": "fake", "object": kind, "created": 0, "model": "fake", "choices": [choice]}).encode()


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def reply(self, data):
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/events":
            self.reply(json.dumps(EVENTS).encode())
        else:
            with open("/work/jwks.json", "rb") as keys:
                self.reply(keys.read())

    def closed(self, seconds):
        """True when the caller closes the connection within the given time."""
        if not select.select([self.connection], [], [], seconds)[0]:
            return False
        try:
            return not self.connection.recv(1, socket.MSG_PEEK)
        except OSError:
            return True

    def do_POST(self):
        raw = self.rfile.read(int(self.headers["content-length"]))
        body = json.loads(raw)
        prompt = body["messages"][-1]["content"]
        if prompt.startswith("stream "):
            self.stream(prompt)
        elif prompt.startswith("wait "):
            EVENTS.append(["started", prompt])
            if self.closed(8):
                EVENTS.append(["cancelled", prompt])
                self.close_connection = True
            else:
                EVENTS.append(["finished", prompt])
                self.reply(completion("done"))
        else:
            self.reply(completion(raw.decode()))

    def stream(self, prompt):
        EVENTS.append(["started", prompt])
        self.close_connection = True
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.send_header("connection", "close")
        self.end_headers()
        try:
            for _ in range(40):
                self.wfile.write(b"data: " + completion("token", stream=True) + b"\n\n")
                self.wfile.flush()
                if self.closed(0.1):
                    EVENTS.append(["cancelled", prompt])
                    return
                time.sleep(0.01)
            self.wfile.write(b"data: [DONE]\n\n")
            EVENTS.append(["finished", prompt])
        except OSError:
            EVENTS.append(["cancelled", prompt])


socketserver.ThreadingTCPServer.daemon_threads = True
socketserver.ThreadingTCPServer(("0.0.0.0", 8000), Handler).serve_forever()
