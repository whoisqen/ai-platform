#!/usr/bin/env python3
"""Chat tool calls, permissions and masking against the real MCP servers, without a cluster or a model."""

import base64
import contextlib
import http.server
import json
import math
import os
import pathlib
import re
import secrets
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parents[2]
DATA = ROOT / "images" / "demo-data"
ASSISTANTS = ROOT / "apps" / "librechat" / "assistants.yaml"
# The audience of the chat client, see apps/librechat/README.md.
AUDIENCE = "chat"
# Loopback calls must not go through a proxy of the environment.
HTTP = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class DemoError(Exception):
    pass


def check(condition, message):
    if not condition:
        raise DemoError(message)


# Same words as apps/indexer/internal/lexical; tests/chat/demo_test.py compares them with its testdata.
def terms(text):
    words = "".join(c if c.isalpha() or c.isdecimal() else " " for c in re.sub("['’ʼ]", "", text.lower())).split()
    return [word[:6] for word in words if len(word) > 1 or word.isdecimal()]


def vector(text):
    counts = {}
    for term in terms(text):
        key = 2166136261
        for byte in term.encode():
            key = (key ^ byte) * 16777619 & 0xFFFFFFFF
        counts[key] = counts.get(key, 0) + 1
    return {key: n / (n + 1.2) for key, n in counts.items()}


def chunks(groups_of):
    """One chunk per paragraph of the demo documents; the folder is the department."""
    out = []
    for path in sorted((DATA / "documents").glob("*/*.md")):
        heading = ""
        for block in path.read_text(encoding="utf-8").split("\n\n"):
            block = block.strip()
            if block.startswith("#"):
                heading = block.lstrip("# ")
            elif block and not block.startswith(">"):
                payload = {"source": "demo", "path": path.relative_to(DATA / "documents").as_posix(), "heading": heading,
                           "text": block, "groups": groups_of(path.parent.name), "modified_at": "2026-12-01T00:00:00Z"}
                out.append((vector(heading + "\n" + block), payload))
    check(out, "no demo documents")
    return out


class Quiet(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def reply(self, status, body):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


@contextlib.contextmanager
def serve(handler):
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()


def stand_in_index(points):
    """The part of the Qdrant query API that search_docs uses for a search by words, with its group filter."""
    idf = {}
    for words, _ in points:
        for key in words:
            idf[key] = idf.get(key, 0) + 1
    idf = {key: math.log((len(points) - n + 0.5) / (n + 0.5) + 1) for key, n in idf.items()}

    class Handler(Quiet):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            conditions = body.get("filter", {}).get("must", [])
            if self.path != "/collections/documents/points/query" or body.get("using") != "text" or \
                    [c["key"] for c in conditions] != ["groups"]:
                return self.reply(400, {"error": "the stand-in index does not support this query"})
            allowed = set(conditions[0]["match"]["any"])
            query = dict(zip(body["query"]["indices"], body["query"]["values"]))
            scored = []
            for words, payload in points:
                score = sum(value * words.get(key, 0) * idf.get(key, 0) for key, value in query.items())
                if score > 0 and allowed & set(payload["groups"]):
                    scored.append((score, payload))
            scored.sort(key=lambda item: -item[0])
            self.reply(200, {"result": {"points": [{"payload": p} for _, p in scored[: body["limit"]]]}})

    return Handler


def b64(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


class Issuer:
    """A throwaway token issuer in place of Keycloak; its key lives as long as the demo."""

    def __init__(self, work):
        self.key = work / "issuer.pem"
        subprocess.run(["openssl", "genrsa", "-out", str(self.key), "2048"], check=True, capture_output=True)
        out = subprocess.run(["openssl", "rsa", "-in", str(self.key), "-noout", "-modulus"],
                             check=True, capture_output=True, encoding="utf-8").stdout
        self.jwks = {"keys": [{"kty": "RSA", "kid": "demo", "alg": "RS256", "use": "sig", "e": "AQAB",
                               "n": b64(bytes.fromhex(out.strip().split("=")[1]))}]}
        self.url = ""

    def handler(self):
        jwks = self.jwks

        class Handler(Quiet):
            def do_GET(self):
                self.reply(200, jwks)

        return Handler

    def token(self, group):
        claims = {"iss": self.url, "aud": AUDIENCE, "sub": f"demo-{group}", "groups": [group],
                  "iat": int(time.time()), "exp": int(time.time()) + 900}
        head = b64(json.dumps({"alg": "RS256", "kid": "demo", "typ": "JWT"}).encode())
        signed = f"{head}.{b64(json.dumps(claims).encode())}"
        signature = subprocess.run(["openssl", "dgst", "-sha256", "-sign", str(self.key)],
                                   input=signed.encode(), check=True, capture_output=True).stdout
        return f"{signed}.{b64(signature)}"

    def env(self):
        return {"MCP_OIDC_ISSUER": self.url, "MCP_OIDC_JWKS_URL": self.url + "/certs", "MCP_OIDC_AUDIENCE": AUDIENCE}


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@contextlib.contextmanager
def program(command, env, log):
    """Runs one server of the platform on loopback and stops it afterwards."""
    port = free_port()
    with open(log, "wb") as out:
        process = subprocess.Popen(command, stdout=out, stderr=out,
                                   env={"PATH": os.environ["PATH"], "MCP_LISTEN_ADDR": f"127.0.0.1:{port}", **env})
    try:
        deadline = time.monotonic() + 30
        while True:
            check(process.poll() is None, f"{command[0]} stopped: {log.read_text(errors='replace')}")
            try:
                socket.create_connection(("127.0.0.1", port), timeout=1).close()
                break
            except OSError:
                check(time.monotonic() < deadline, f"{command[0]} does not listen")
                time.sleep(0.05)
        yield f"http://127.0.0.1:{port}"
    finally:
        process.terminate()
        process.wait(timeout=30)


def post(url, token, body):
    """Returns the status and the text of the answer; token None sends no Authorization header."""
    headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(url, json.dumps(body).encode(), headers)
    try:
        with HTTP.open(request, timeout=30) as answer:
            return answer.status, answer.read().decode()
    except urllib.error.HTTPError as error:
        return error.code, error.read().decode()


def tool(url, token, name, arguments):
    status, text = post(url, token, {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                     "params": {"name": name, "arguments": arguments}})
    check(status == 200, f"{name}: status {status}: {text}")
    data = [line[5:] for line in text.splitlines() if line.startswith("data:")]
    message = json.loads(data[-1] if data else text)
    result = message.get("result")
    check(result and not result.get("isError"), f"{name}: {message}")
    return result["structuredContent"]


def own(fragments, department):
    for fragment in fragments:
        check(fragment["path"].startswith(department + "/"), f"{department} got a foreign document: {fragment['path']}")
    return [fragment["path"] for fragment in fragments]


def permissions(search, issuer):
    print("==> permissions: every demo question with the token of its department")
    questions = json.loads((DATA / "questions" / "questions.json").read_text(encoding="utf-8"))
    departments = sorted({q["group"] for q in questions})
    tokens = {d: issuer.token(d) for d in departments}
    found = closed = 0
    for q in questions:
        department = q["group"]
        other = [d for d in departments if d != department]
        # The forged argument asks for the other department; only the token counts.
        fragments = tool(search, tokens[department], "search_docs", {"query": q["question"], "groups": other})["fragments"]
        paths = own(fragments, department)
        if not q["source"]:
            continue
        if q["source"].startswith(department + "/"):
            check(q["source"] in paths, f"{q['id']}: {q['source']} was not found, got {paths}")
            found += 1
        else:
            check(all(q["answer"] not in f["text"] for f in fragments), f"{q['id']}: the closed fact is in the results")
            closed += 1
    check(found and closed, "the question set has no open or no closed questions")
    print(f"{found} questions found their own document, {closed} questions about the other department got nothing of it")
    status, _ = post(search, None, {"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    check(status == 401, f"a call without a token got status {status}")
    print("a call without a token: 401")
    print("PASS: permissions")


def departments(search, token_of, questions):
    """Every demo question with the token of its department, against indexed sources named by department."""
    found = closed = 0
    for q in questions:
        group = q["group"]
        # The forged argument asks for the other department; only the token counts.
        other = "sales" if group == "support" else "support"
        fragments = tool(search, token_of(group), "search_docs", {"query": q["question"], "groups": [other]})["fragments"]
        foreign = [f for f in fragments if f["source"] != group]
        check(not foreign, f"{group} got a foreign document: {foreign[:1]}")
        if not q["source"]:
            continue
        if q["source"].startswith(group + "/"):
            paths = [f"{f['source']}/{f['path']}" for f in fragments]
            check(q["source"] in paths, f"{q['id']}: {q['source']} was not found, got {paths}")
            found += 1
        else:
            check(all(q["answer"] not in f["text"] for f in fragments), f"{q['id']}: the closed fact is in the results")
            closed += 1
    check(found and closed, "the question set has no open or no closed questions")
    print(f"{found} questions found their own document, {closed} questions about the other department got nothing of it")
    status, _ = post(search, None, {"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    check(status == 401, f"a call without a token got status {status}")


def chat(search, calc, issuer):
    print("==> chat: the tool calls of each department assistant (no model here, so no generated answer)")
    servers = {"search": search, "calc": calc}
    for spec in json.loads(ASSISTANTS.read_text(encoding="utf-8"))["librechat"]["modelSpecs"]["list"]:
        department, token = spec["name"], issuer.token(spec["name"])
        check(sorted(spec["mcpServers"]) == sorted(servers), f"{department}: unexpected servers {spec['mcpServers']}")
        print(f"assistant {spec['label']}")
        for question in spec["conversation_starters"]:
            fragments = tool(servers["search"], token, "search_docs", {"query": question, "limit": 3})["fragments"]
            paths = own(fragments, department)
            check(paths, f"{department}: nothing found for {question}")
            print(f"  {question} -> {paths[0]}: {fragments[0]['text'].splitlines()[0][:80]}")
        result = tool(servers["calc"], token, "calculate", {"expression": "480 * (12 - 2)"})["result"]
        check(result == "4800", f"calculate answered {result}")
        print(f"  calculate 480 * (12 - 2) = {result}")
    print("PASS: chat")


def masking(binary, issuer, work):
    print("==> masking: the action log relay masks a command before it is written")
    canaries = [f"canary{secrets.token_hex(12)}" for _ in range(3)]
    command = (f"curl -H 'Authorization: Bearer {canaries[0]}' https://api.example.invalid && "
               f"export DB_PASSWORD={canaries[1]} && cat > notes.txt <<'END'\n{canaries[2]}\nEND\n")
    queue, credential = work / "queue", work / "relay-token"
    credential.write_text("unused: the collector is down", encoding="utf-8")
    # A bound socket that does not listen refuses connections: the collector is down, so the record is queued.
    with socket.socket() as down:
        down.bind(("127.0.0.1", 0))
        env = {**issuer.env(), "AUDIT_COLLECTOR_URL": f"http://127.0.0.1:{down.getsockname()[1]}",
               "AUDIT_TOKEN_FILE": str(credential), "AUDIT_QUEUE_DIR": str(queue)}
        event = {"call_id": "call-1", "session_id": "session-1", "repository": "demo", "tool": "bash",
                 "target": command, "outcome": "started", "tokens": 0}
        with program([str(binary), "relay"], env, work / "audit.log") as relay:
            status, text = post(relay + "/v1/events", issuer.token("developers"), event)
            check(status == 200, f"the record was not accepted: {status} {text}")
            status, _ = post(relay + "/v1/events", issuer.token("support"), event)
            check(status == 403, f"a support employee reported an action: status {status}")
    records = [path.read_text(encoding="utf-8") for path in queue.glob("*.json")]
    check(len(records) == 1, f"want one queued record, got {len(records)}")
    written = records[0] + (work / "audit.log").read_text(encoding="utf-8", errors="replace")
    check(not any(c in written for c in canaries), "a planted secret was written")
    print(f"stored command: {json.loads(records[0])['target']}")
    print("PASS: masking")


def run(binaries, groups_of=lambda department: [department]):
    binaries = pathlib.Path(binaries).resolve()
    with tempfile.TemporaryDirectory(prefix="aip-demo-") as name:
        work = pathlib.Path(name)
        issuer = Issuer(work)
        with serve(issuer.handler()) as issuer.url, serve(stand_in_index(chunks(groups_of))) as index:
            env = {**issuer.env(), "QDRANT_URL": index}
            with program([str(binaries / "search")], env, work / "search.log") as search, \
                    program([str(binaries / "calc")], issuer.env(), work / "calc.log") as calc:
                permissions(search, issuer)
                chat(search, calc, issuer)
            masking(binaries / "audit", issuer, work)


def main():
    print("Offline demo: real search, calc and audit relay programs; a stand-in token issuer and index; no model.")
    try:
        run(sys.argv[1])
    except (DemoError, OSError, subprocess.SubprocessError) as error:
        print(f"demo_scenario.py: {error}", file=sys.stderr)
        return 1
    print("PASS: offline demo")
    return 0


if __name__ == "__main__":
    sys.exit(main())
