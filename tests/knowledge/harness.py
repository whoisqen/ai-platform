"""Shared fakes and process helpers for the knowledge tests; only the standard library."""

import base64
import json
import math
import os
import pathlib
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = pathlib.Path(__file__).resolve().parents[2]
AUDIENCE = "mcp-test"


def b64(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def serve(handle):
    """Starts a JSON server on 127.0.0.1; handle(method, path, body) returns status and reply."""

    class Handler(BaseHTTPRequestHandler):
        def respond(self):
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length) or b"null")
            status, reply = handle(self.command, self.path.split("?")[0], body)
            data = json.dumps(reply).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        do_GET = do_POST = do_PUT = respond

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}"


class Issuer:
    """Token issuer with a throwaway RSA key made by openssl."""

    def __init__(self, directory):
        self.key = str(pathlib.Path(directory) / "issuer.pem")
        self.openssl("genrsa", "-out", self.key, "2048")
        modulus = self.openssl("rsa", "-in", self.key, "-noout", "-modulus")
        n = bytes.fromhex(modulus.decode().strip().split("=", 1)[1])
        jwk = {"kty": "RSA", "alg": "RS256", "use": "sig", "kid": "test", "n": b64(n), "e": "AQAB"}
        self.server, self.url = serve(lambda *_: (200, {"keys": [jwk]}))

    @staticmethod
    def openssl(*args, data=None):
        return subprocess.run(["openssl", *args], input=data, capture_output=True, check=True).stdout

    def token(self, groups, lifetime=600, audience=AUDIENCE, subject="tester"):
        header = {"alg": "RS256", "kid": "test", "typ": "JWT"}
        claims = {"iss": self.url, "aud": audience, "sub": subject, "groups": groups, "exp": int(time.time()) + lifetime}
        signed = ".".join(b64(json.dumps(part).encode()) for part in (header, claims))
        signature = self.openssl("dgst", "-sha256", "-sign", self.key, data=signed.encode())
        return f"{signed}.{b64(signature)}"

    def environment(self):
        return {"MCP_OIDC_ISSUER": self.url, "MCP_OIDC_JWKS_URL": self.url + "/keys", "MCP_OIDC_AUDIENCE": AUDIENCE}


class Models:
    """Fake embedding model and reranker."""

    def __init__(self):
        self.down = False
        self.server, self.url = serve(self.handle)

    def handle(self, method, path, body):
        if self.down:
            return 503, {}
        if path == "/v1/embeddings":
            return 200, {"data": [{"index": i, "embedding": [1.0, len(t) % 7 / 7]} for i, t in enumerate(body["input"])]}
        return 200, {"results": [{"index": i, "relevance_score": -i} for i in range(len(body["documents"]))]}


def matches(point, condition):
    if "has_id" in condition:
        return point["id"] in condition["has_id"]
    value = point["payload"].get(condition["key"])
    if "range" in condition:
        bounds = condition["range"]
        return value is not None and value > bounds.get("gt", -math.inf) and value <= bounds.get("lte", math.inf)
    wanted = condition["match"]
    values = value if isinstance(value, list) else [value]
    return any(v in wanted["any"] for v in values) if "any" in wanted else wanted["value"] in values


def allowed(point, filtering):
    filtering = filtering or {}
    return all(matches(point, c) for c in filtering.get("must", [])) and not any(
        matches(point, c) for c in filtering.get("must_not", []))


def score(point, query, using):
    stored = point["vector"].get(using or "dense")
    if isinstance(query, dict):
        weights = dict(zip(stored["indices"], stored["values"]))
        return sum(v * weights.get(i, 0) for i, v in zip(query["indices"], query["values"]))
    norm = math.hypot(*query) * math.hypot(*stored)
    return sum(a * b for a, b in zip(query, stored)) / norm if norm else 0


class Qdrant:
    """The part of the Qdrant REST API that the indexer and search use."""

    def __init__(self):
        self.collections, self.aliases, self.queries = {}, {}, []
        self.leaky = False
        self.lock = threading.Lock()
        self.server, self.url = serve(self.handle)

    def select(self, points, query, using, filtering, limit):
        found = [p for p in points.values() if self.leaky or allowed(p, filtering)]
        ranked = sorted(found, key=lambda p: -score(p, query, using))
        if isinstance(query, dict) and not self.leaky:
            ranked = [p for p in ranked if score(p, query, using) > 0]
        return ranked[:limit]

    def handle(self, method, path, body):
        with self.lock:
            return self.route(method, path, body)

    def route(self, method, path, body):
        if path == "/collections/aliases":
            for action in body["actions"]:
                if "delete_alias" in action:
                    self.aliases.pop(action["delete_alias"]["alias_name"], None)
                else:
                    created = action["create_alias"]
                    self.aliases[created["alias_name"]] = created["collection_name"]
            return 200, {"result": True}
        if path == "/aliases":
            listed = [{"alias_name": a, "collection_name": c} for a, c in self.aliases.items()]
            return 200, {"result": {"aliases": listed}}
        _, _, name, *rest = path.split("/")
        action = "/".join(rest)
        name = self.aliases.get(name, name)
        if method == "PUT" and not action:
            self.collections.setdefault(name, {})
            return 200, {"result": True}
        points = self.collections.get(name)
        if points is None:
            return 404, {"status": "not found"}
        if action == "points":
            points.update({p["id"]: p for p in body["points"]})
        elif action == "points/delete":
            for key in [k for k, p in points.items() if allowed(p, body["filter"])]:
                del points[key]
        elif action == "points/payload":
            for point in points.values():
                if allowed(point, body["filter"]):
                    point["payload"].update(body["payload"])
        elif action == "points/scroll":
            found = sorted((p for p in points.values() if allowed(p, body.get("filter"))), key=lambda p: p["id"])
            found = [p for p in found if p["id"] >= (body.get("offset") or "")]
            limit = body.get("limit", 10)
            reply = {"points": [{"id": p["id"], "payload": p["payload"]} for p in found[:limit]],
                     "next_page_offset": found[limit]["id"] if len(found) > limit else None}
            return 200, {"result": reply}
        elif action == "points/query":
            self.queries.append(body)
            limit = body.get("limit", 10)
            if "prefetch" in body:
                merged = {}
                for branch in body["prefetch"]:
                    chosen = self.select(points, branch["query"], branch["using"], branch.get("filter"), branch["limit"])
                    for rank, point in enumerate(chosen):
                        merged[point["id"]] = merged.get(point["id"], 0) + 1 / (rank + 2)
                found = [points[k] for k in sorted(merged, key=lambda k: -merged[k])
                         if self.leaky or allowed(points[k], body.get("filter"))][:limit]
            else:
                found = self.select(points, body["query"], body.get("using"), body.get("filter"), limit)
            return 200, {"result": {"points": [{"id": p["id"], "payload": p["payload"]} for p in found]}}
        return 200, {"result": True}


def build(module, package, output):
    subprocess.run(["go", "-C", str(ROOT / module), "build", "-o", str(output), package], check=True)


class Process:
    """A program under test; its output goes to a log file."""

    def __init__(self, binary, environment, log, port=None):
        self.log = pathlib.Path(log)
        with self.log.open("ab") as output:
            base = {k: os.environ[k] for k in ("PATH", "HOME", "TMPDIR") if k in os.environ}
            self.process = subprocess.Popen([str(binary)], env={**base, **environment}, stdout=output, stderr=output)
        if port:
            self.wait_port(port)

    def wait_port(self, port):
        deadline = time.time() + 20
        while time.time() < deadline:
            if self.process.poll() is not None:
                break
            with socket.socket() as sock:
                if sock.connect_ex(("127.0.0.1", port)) == 0:
                    return
            time.sleep(0.05)
        raise RuntimeError(f"program did not listen: {self.log.read_text()}")

    def stop(self):
        self.process.terminate()
        self.process.wait(timeout=20)


def post_mcp(url, token, method, params):
    """One stateless MCP request; returns the HTTP status and the JSON-RPC reply."""
    headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
    try:
        with urllib.request.urlopen(urllib.request.Request(url, data, headers), timeout=30) as response:
            text = response.read().decode()
    except urllib.error.HTTPError as error:
        return error.code, json.loads(error.read() or b"{}")
    lines = [line[5:] for line in text.splitlines() if line.startswith("data:")]
    return 200, json.loads(lines[-1] if lines else text)


def call_tool(url, token, name, arguments):
    status, reply = post_mcp(url, token, "tools/call", {"name": name, "arguments": arguments})
    if status != 200:
        raise AssertionError(f"{name}: HTTP {status} {reply}")
    return reply["result"]
