#!/usr/bin/env python3
"""Acceptance tests of the coding agent action log; AIP_CONTAINER=1 adds PostgreSQL and the archive."""

import base64
import json
import os
import re
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
import uuid
from datetime import date, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

ROOT = Path(__file__).resolve().parents[2]
PLUGIN = ROOT / "apps/agent/plugins/action-log/index.ts"
IMAGE = "ghcr.io/cloudnative-pg/postgresql:19.0-standard-trixie@sha256:d4d779d419b39affea1877ef054e387c2738eef11e22d87ef8f0658b9fa48cf0"
CONTAINER = os.environ.get("AIP_CONTAINER") == "1"
SECRET = "canary-secret-7f3a"
CANARY = "canary-phrase-91bc"
WORK = Path()
BINARY = Path()


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def b64(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def serve(handler):
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_port}"


def stop_server(server):
    server.shutdown()
    server.server_close()


class Quiet(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def answer(self, status, body=b"", headers=()):
        self.send_response(status)
        for name, value in headers:
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)


class Issuer:
    def __init__(self):
        self.key = WORK / "issuer.pem"
        subprocess.run(["openssl", "genrsa", "-out", self.key, "2048"], check=True, capture_output=True)
        out = subprocess.run(["openssl", "rsa", "-in", self.key, "-noout", "-modulus"], check=True, capture_output=True, text=True)
        modulus = bytes.fromhex(out.stdout.strip().split("=")[1])
        jwks = json.dumps({"keys": [{"kty": "RSA", "alg": "RS256", "kid": "k", "n": b64(modulus), "e": "AQAB"}]}).encode()

        class Keys(Quiet):
            def do_GET(self):
                self.answer(200, jwks)

        self.server, self.url = serve(Keys)

    def token(self, subject, groups=("developers",)):
        claims = {"iss": self.url, "aud": "audit", "sub": subject, "exp": int(time.time()) + 600, "groups": list(groups)}
        head = b64(json.dumps({"alg": "RS256", "kid": "k"}).encode()) + "." + b64(json.dumps(claims).encode())
        signed = subprocess.run(["openssl", "dgst", "-sha256", "-sign", self.key], input=head.encode(), check=True, capture_output=True)
        return head + "." + b64(signed.stdout)

    def env(self):
        return {"MCP_OIDC_ISSUER": self.url, "MCP_OIDC_JWKS_URL": self.url + "/keys", "MCP_OIDC_AUDIENCE": "audit"}


def start(case, mode, env):
    port = free_port()
    log = open(WORK / f"{mode}-{port}.log", "wb")
    process = subprocess.Popen([BINARY, mode], env={**os.environ, **env, "MCP_LISTEN_ADDR": f"127.0.0.1:{port}"}, stdout=log, stderr=log)

    def stop():
        process.terminate()
        process.wait(timeout=20)
        log.close()

    case.addCleanup(stop)
    for _ in range(100):
        try:
            socket.create_connection(("127.0.0.1", port), 0.2).close()
            return f"http://127.0.0.1:{port}"
        except OSError:
            if process.poll() is not None:
                break
            time.sleep(0.1)
    raise AssertionError(f"{mode} did not start: {Path(log.name).read_text()}")


def post(url, body, token):
    request = urllib.request.Request(url, json.dumps(body).encode(), {"Authorization": "Bearer " + token})
    try:
        with urllib.request.urlopen(request, timeout=10) as answer:
            return answer.status
    except urllib.error.HTTPError as error:
        return error.code


def event(call, tool, target, outcome="started"):
    return {"call_id": call, "session_id": "s1", "repository": "demo", "tool": tool, "target": target, "outcome": outcome, "commit": "a" * 40, "tokens": 42}


# Runs the real plugin the way OpenCode calls it: hooks and events.
DRIVER = """
import { ActionLog } from %s;
const [directory, steps] = [process.argv[2], JSON.parse(process.argv[3])];
const hooks = await ActionLog({ directory });
const result = [];
for (const s of steps) {
  try {
    if (s.hook === "event") await hooks.event({ event: s.event });
    else if (s.hook === "before") await hooks["tool.execute.before"]({ tool: s.tool, sessionID: "s1", callID: s.call }, { args: s.args });
    else await hooks["tool.execute.after"]({ tool: s.tool, sessionID: "s1", callID: s.call, args: s.args }, { title: "t", output: %s, metadata: s.metadata ?? {} });
    result.push("ok");
  } catch (error) {
    result.push("blocked");
  }
}
console.log(JSON.stringify(result));
"""

SESSION = [
    {"hook": "event", "event": {"type": "message.updated", "properties": {"info": {"id": "m1", "sessionID": "s1", "role": "assistant", "tokens": {"input": 100, "output": 20, "reasoning": 0, "cache": {"read": 3, "write": 0}}}}}},
    {"hook": "before", "tool": "read", "call": "c1", "args": {"filePath": "src/main.go"}},
    {"hook": "after", "tool": "read", "call": "c1", "args": {"filePath": "src/main.go"}},
    {"hook": "before", "tool": "write", "call": "c2", "args": {"filePath": "a.txt", "content": CANARY}},
    {"hook": "after", "tool": "write", "call": "c2", "args": {"filePath": "a.txt", "content": CANARY}},
    {"hook": "before", "tool": "bash", "call": "c3", "args": {"command": f"cat > b <<EOF\n{CANARY}\nEOF\ndeploy --token {SECRET}", "description": CANARY}},
    {"hook": "after", "tool": "bash", "call": "c3", "args": {}, "metadata": {"exit": 1}},
    {"hook": "before", "tool": "apply_patch", "call": "c4", "args": {"patchText": f"*** Begin Patch\n*** Add File: c.txt\n+{CANARY}\n*** End Patch"}},
    {"hook": "event", "event": {"type": "permission.asked", "properties": {"id": "p1", "sessionID": "s1", "tool": {"callID": "c4"}}}},
    {"hook": "event", "event": {"type": "permission.replied", "properties": {"sessionID": "s1", "requestID": "p1", "reply": "reject"}}},
    {"hook": "before", "tool": "infra_logs", "call": "c6", "args": {"name": "gateway", "query": CANARY}},
    {"hook": "after", "tool": "infra_logs", "call": "c6", "args": {}},
    {"hook": "before", "tool": "task", "call": "c5", "args": {"subagent_type": "general", "prompt": CANARY, "description": CANARY}},
    {"hook": "event", "event": {"type": "message.part.updated", "properties": {"part": {"type": "tool", "tool": "task", "callID": "c5", "sessionID": "s1", "state": {"status": "error", "error": CANARY, "input": {}}}}}},
]


def run_plugin(relay, token, steps):
    driver = WORK / "driver.mjs"
    driver.write_text(DRIVER % (json.dumps(PLUGIN.as_uri()), json.dumps(CANARY)))
    token_file = WORK / "user-token"
    token_file.write_text(token)
    env = {**os.environ, "AUDIT_RELAY_URL": relay, "AUDIT_TOKEN_FILE": str(token_file)}
    out = subprocess.run(["node", driver, WORK, json.dumps(steps)], env=env, check=True, capture_output=True, text=True)
    return json.loads(out.stdout.splitlines()[-1])


class Collector(Quiet):
    """A stand-in collector whose outage the test controls."""

    records = []
    down = False

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        if type(self).down:
            return self.answer(503)
        type(self).records.append(json.loads(body))
        self.answer(200)


class Relay(unittest.TestCase):
    def setUp(self):
        Collector.records, Collector.down = [], False
        self.issuer = Issuer()
        self.addCleanup(stop_server, self.issuer.server)
        server, self.collector = serve(Collector)
        self.addCleanup(stop_server, server)
        self.queue = Path(tempfile.mkdtemp(dir=WORK))
        (WORK / "relay-token").write_text("relay-credential")

    def relay(self, size=100):
        return start(self, "relay", {
            **self.issuer.env(), "AUDIT_COLLECTOR_URL": self.collector, "AUDIT_TOKEN_FILE": str(WORK / "relay-token"),
            "AUDIT_QUEUE_DIR": str(self.queue), "AUDIT_QUEUE_MAX": str(size), "AUDIT_FLUSH_INTERVAL": "200ms",
        })

    def test_scripted_session_is_recorded_without_content(self):
        self.assertEqual(run_plugin(self.relay(), self.issuer.token("alice"), SESSION), ["ok"] * len(SESSION))
        records = Collector.records
        finals = {r["call_id"]: (r["tool"], r["outcome"]) for r in records if r["outcome"] != "started"}
        self.assertEqual(finals, {"c1": ("read", "succeeded"), "c2": ("write", "succeeded"), "c3": ("bash", "failed"), "c4": ("apply_patch", "denied"), "c5": ("task", "failed"), "c6": ("infra_logs", "succeeded")})
        self.assertEqual(len(records), 12)
        self.assertEqual({r["target"] for r in records if r["call_id"] == "c6"}, {"gateway"})
        for record in records:
            self.assertEqual((record["starter"], record["session_id"], record["tokens"]), ("alice", "s1", 123))
            self.assertTrue(record["repository"])
            self.assertIn("commit", record)
        targets = {r["call_id"]: r["target"] for r in records}
        self.assertEqual((targets["c2"], targets["c4"], targets["c5"]), ("a.txt", "c.txt", "general"))
        self.assertIn("deploy --token", targets["c3"])
        self.assertNotIn(CANARY, json.dumps(records))
        self.assertNotIn(SECRET, json.dumps(records))

    def test_mcp_tools_name_their_object(self):
        # OpenCode names an MCP tool "<server>_<tool>".
        calls = [("infra_infra_logs", {"environment": "local", "service": "gateway", "since": "1h"}),
                 ("infra_infra_state", {"environment": "local", "kind": "pod", "name": "gateway-1"}),
                 ("search_search_docs", {"query": CANARY, "limit": 5})]
        steps = [{"hook": "before", "tool": tool, "call": f"c{i}", "args": args} for i, (tool, args) in enumerate(calls)]
        self.assertEqual(run_plugin(self.relay(), self.issuer.token("alice"), steps), ["ok"] * len(steps))
        self.assertEqual([r["target"] for r in Collector.records], ["local/gateway", "local/pod/gateway-1", ""])

    def test_token_of_another_group_is_refused(self):
        relay = self.relay()
        self.assertEqual(post(relay + "/v1/events", event("c1", "bash", "ls"), self.issuer.token("bob", ["sales"])), 403)
        self.assertEqual(post(relay + "/v1/events", event("c1", "bash", "ls"), "forged"), 401)
        self.assertEqual(Collector.records, [])

    def test_outage_queues_masked_records_and_delivers_them_later(self):
        relay, token = self.relay(), self.issuer.token("alice")
        Collector.down = True
        steps = [{"hook": "before", "tool": "read", "call": "c1", "args": {"filePath": "a"}},
                 {"hook": "before", "tool": "bash", "call": "c2", "args": {"command": f"x --password {SECRET}"}}]
        self.assertEqual(run_plugin(relay, token, steps), ["ok", "ok"])
        queued = "".join(p.read_text() for p in self.queue.iterdir())
        self.assertNotIn(SECRET, queued)
        self.assertNotIn(token, queued)
        self.assertNotIn("relay-credential", queued)
        Collector.down = False
        for _ in range(50):
            if len(Collector.records) == 2:
                break
            time.sleep(0.1)
        self.assertEqual({r["call_id"] for r in Collector.records}, {"c1", "c2"})

    def test_outage_with_full_queue_blocks_changes_not_reads(self):
        relay, token = self.relay(size=1), self.issuer.token("alice")
        Collector.down = True
        steps = [{"hook": "before", "tool": "bash", "call": "c1", "args": {"command": "ls"}},
                 {"hook": "before", "tool": "edit", "call": "c2", "args": {"filePath": "a"}},
                 {"hook": "before", "tool": "read", "call": "c3", "args": {"filePath": "a"}}]
        self.assertEqual(run_plugin(relay, token, steps), ["blocked", "blocked", "ok"])

    def test_outage_with_unwritable_queue_blocks_changes(self):
        relay, token = self.relay(), self.issuer.token("alice")
        Collector.down = True
        shutil.rmtree(self.queue)
        self.queue.write_text("")
        steps = [{"hook": "before", "tool": "bash", "call": "c1", "args": {"command": "ls"}},
                 {"hook": "before", "tool": "grep", "call": "c2", "args": {"pattern": CANARY, "path": "src"}}]
        self.assertEqual(run_plugin(relay, token, steps), ["blocked", "ok"])

    def test_unreachable_relay_blocks_changes_not_reads(self):
        steps = [{"hook": "before", "tool": "bash", "call": "c1", "args": {"command": "ls"}},
                 {"hook": "before", "tool": "read", "call": "c2", "args": {"filePath": "a"}}]
        self.assertEqual(run_plugin(f"http://127.0.0.1:{free_port()}", "t", steps), ["blocked", "ok"])


class Bucket(Quiet):
    """A versioned bucket, path style: a delete without a version only adds a marker."""

    # key -> {version: data, or None for a delete marker}, oldest first
    versions = {}

    @classmethod
    def current(cls):
        latest = {k: list(v.values())[-1] for k, v in cls.versions.items() if v}
        return {k: data for k, data in latest.items() if data is not None}

    def key(self):
        return unquote(urlsplit(self.path).path).lstrip("/").partition("/")[2]

    def do_GET(self):
        query = parse_qs(urlsplit(self.path).query, keep_blank_values=True)
        prefix = query.get("prefix", [""])[0]
        if "location" in query:
            return self.answer(200, b"<LocationConstraint>us-east-1</LocationConstraint>")
        if "versions" in query:
            found = ""
            for key, versions in self.versions.items():
                for version, data in versions.items():
                    if key.startswith(prefix):
                        kind = "DeleteMarker" if data is None else "Version"
                        found += f"<{kind}><Key>{key}</Key><VersionId>{version}</VersionId></{kind}>"
            return self.answer(200, f"<ListVersionsResult><IsTruncated>false</IsTruncated>{found}</ListVersionsResult>".encode())
        data = self.current().get(self.key())
        if data is None:
            return self.answer(404)
        self.answer(200, data, [("Last-Modified", "Mon, 01 Mar 2027 00:00:00 GMT"), ("ETag", '"e"')])

    do_HEAD = do_GET

    def do_PUT(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        if "STREAMING" in self.headers.get("x-amz-content-sha256", ""):
            plain = b""
            while body:
                head, _, body = body.partition(b"\r\n")
                size = int(head.split(b";")[0], 16)
                if size == 0:
                    break
                plain, body = plain + body[:size], body[size + 2:]
            body = plain
        self.versions.setdefault(self.key(), {})[uuid.uuid4().hex] = body
        self.answer(200, headers=[("ETag", '"e"')])

    def do_DELETE(self):
        version = parse_qs(urlsplit(self.path).query).get("versionId")
        if version:
            self.versions.get(self.key(), {}).pop(version[0], None)
        else:
            self.versions.setdefault(self.key(), {})[uuid.uuid4().hex] = None
        self.answer(204)


@unittest.skipUnless(CONTAINER, "AIP_CONTAINER=1 is not set: PostgreSQL, collector and archive are NOT checked")
class Database(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.name = f"audit-test-{uuid.uuid4().hex[:8]}"
        script = 'initdb -D /tmp/db -U postgres -A trust --encoding=UTF8 --locale=C && echo "host all all all trust" >> /tmp/db/pg_hba.conf && exec postgres -D /tmp/db -h "*" -k /tmp'
        subprocess.run(["docker", "run", "-d", "--rm", "--name", cls.name, "-p", "127.0.0.1::5432", IMAGE, "bash", "-c", script], check=True, capture_output=True)
        cls.addClassCleanup(subprocess.run, ["docker", "stop", cls.name], capture_output=True)
        for _ in range(60):
            if subprocess.run(["docker", "exec", cls.name, "pg_isready", "-q", "-h", "127.0.0.1"]).returncode == 0:
                break
            time.sleep(1)
        cls.port = subprocess.run(["docker", "port", cls.name, "5432/tcp"], check=True, capture_output=True, text=True).stdout.split(":")[-1].strip()
        subprocess.run([BINARY, "migrate"], env={**os.environ, "AUDIT_DATABASE_URL": cls.url("postgres")}, check=True, capture_output=True)
        cls.sql("postgres", "CREATE ROLE collector LOGIN IN ROLE audit_writer; CREATE ROLE archiver LOGIN IN ROLE audit_archiver;")

    @classmethod
    def url(cls, user):
        return f"postgres://{user}@127.0.0.1:{cls.port}/postgres?sslmode=disable"

    @classmethod
    def sql(cls, user, statement):
        return subprocess.run(["docker", "exec", cls.name, "psql", "-h", "/tmp", "-U", user, "-d", "postgres", "-qtAv", "ON_ERROR_STOP=1", "-c", statement], capture_output=True, text=True)

    def test_collector_appends_and_the_archive_moves_and_expires(self):
        issuer = Issuer()
        self.addCleanup(stop_server, issuer.server)
        collector = start(self, "collector", {**issuer.env(), "AUDIT_DATABASE_URL": self.url("collector"), "AUDIT_RELAY_SUBJECT": "relay"})
        record = {**event("c1", "bash", f"x --password {SECRET}"), "id": "r1", "starter": "alice", "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
        self.assertEqual(post(collector + "/v1/records", record, issuer.token("alice")), 403)
        relay = issuer.token("relay", [])
        for _ in range(2):
            self.assertEqual(post(collector + "/v1/records", record, relay), 200)
        stored = self.sql("postgres", "SELECT starter, repository, tool, target, outcome, commit, tokens FROM audit.actions").stdout.strip()
        self.assertEqual(stored, f"alice|demo|bash|x --password [REDACTED]|started|{'a' * 40}|42")

        for statement in ("UPDATE audit.actions SET outcome='x'", "DELETE FROM audit.actions", "TRUNCATE audit.actions", "SELECT * FROM audit.actions", "DROP TABLE audit.actions", "SELECT audit.drop_partition(current_date - 40, 0)"):
            result = self.sql("collector", statement)
            self.assertRegex(result.stderr, "permission denied|must be owner", statement)
        self.assertIn("younger than 30 days", self.sql("archiver", "SELECT audit.drop_partition(current_date, 1)").stderr)

        old = date.today() - timedelta(days=40)
        self.sql("postgres", f"SELECT audit.ensure_partitions('{old}', '{old}')")
        self.sql("postgres", f"INSERT INTO audit.actions SELECT 'old', call_id, '{old} 10:00+00', starter, session_id, repository, tool, target, outcome, commit, tokens FROM audit.actions")
        expired = date.today() - timedelta(days=400)
        # One object still current and one that an earlier delete only hid.
        Bucket.versions = {f"audit/{expired:%Y/%m/%d}/0a1b.jsonl.zst": {"v1": b"old"}, f"audit/{expired:%Y/%m/%d}/2c3d.jsonl.zst": {"v2": b"hidden", "v3": None}}
        server, s3 = serve(Bucket)
        self.addCleanup(stop_server, server)
        env = {**os.environ, "AUDIT_DATABASE_URL": self.url("archiver"), "AUDIT_S3_ENDPOINT": s3, "AUDIT_S3_BUCKET": "audit", "AWS_ACCESS_KEY_ID": "test", "AWS_SECRET_ACCESS_KEY": "test"}
        done = subprocess.run([BINARY, "archive"], env=env, capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)

        self.assertEqual(self.sql("postgres", "SELECT id FROM audit.actions").stdout.strip(), "r1")
        left = {k: v for k, v in Bucket.versions.items() if v}
        self.assertEqual(len(left), 1, left)
        [(key, data)] = Bucket.current().items()
        self.assertTrue(re.fullmatch(rf"audit/{old:%Y/%m/%d}/[0-9a-f]+\.jsonl\.zst", key), key)
        self.assertEqual(data[:4], b"\x28\xb5\x2f\xfd")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        WORK = Path(directory)
        BINARY = WORK / "audit"
        build = subprocess.run(["go", "-C", ROOT / "apps/mcp-servers", "build", "-o", BINARY, "./cmd/audit"], capture_output=True, text=True)
        if build.returncode != 0:
            raise SystemExit("FAIL: cannot build the audit program:\n" + build.stderr)
        unittest.main()
