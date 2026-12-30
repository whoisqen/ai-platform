#!/usr/bin/env python3
"""Known dependencies and closed nodes of the graph: indexer build, Neo4j and query_graph (007, T027).

Needs Docker, Go and openssl. Starts one Neo4j container and one graph server, and stops only those.
"""

import base64
import contextlib
import http.server
import json
import os
import pathlib
import socket
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parents[2]
IMAGE = os.environ.get("NEO4J_TEST_IMAGE", "")
# Fixed test value of a throwaway container that listens on 127.0.0.1 only.
PASSWORD = "local-test-password"

# Demo repositories: name, owner team, groups, files.
REPOSITORIES = [
    ("billing-api", "payments", ["developers", "hr"], {"main.go": "package main\n"}),
    ("checkout", "storefront", ["developers"], {"client.go": 'const billing = "http://billing-api:8080/v1/charge"\n'}),
    ("notifications", "messaging", ["developers"], {"config.yaml": "url: http://checkout.shop.svc.cluster.local/events\n"}),
    ("hr-payroll", "people-it", ["hr"], {"pay.py": 'URL = "https://billing-api.payments.svc/v1/payout"\n'}),
    ("reporting", "analytics", ["developers"], {"report.ts": 'fetch("http://hr-payroll/v1/summary")\n'}),
    # A public domain and a test file are not dependencies.
    ("landing", "web", ["developers"], {"site.ts": 'fetch("https://billing-api.example.com/")\n',
                                        "site_test.ts": 'fetch("http://billing-api/")\n'}),
]

RECORDS = {
    "crm": (["sales", "support"], [{"kind": "customer", "id": "romashka", "name": "Клієнт Ромашка", "owner": "sales"}]),
    "helpdesk": (["support"], [{"kind": "ticket", "id": "HD-17", "name": "Не проходить оплата",
                                "service": "billing-api", "customer": "romashka", "owner": "support"}]),
}


def b64(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def run(*args, **kwargs):
    result = subprocess.run(args, capture_output=True, **kwargs)
    if result.returncode != 0:
        raise RuntimeError(f"{' '.join(args[:4])}: {result.stderr.decode(errors='replace')[-2000:]}")
    return result.stdout


# Requests to the local servers must not go through a proxy.
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def request(url, body=None, headers=None):
    req = urllib.request.Request(url, data=body, headers=headers or {})
    try:
        with OPENER.open(req, timeout=20) as response:
            return response.status, response.read().decode()
    except urllib.error.HTTPError as error:
        return error.code, error.read().decode()


class Issuer:
    """A token issuer with a temporary RSA key, signing with openssl."""

    def __init__(self, work):
        self.key = work / "key.pem"
        run("openssl", "genrsa", "-out", str(self.key), "2048")
        modulus = run("openssl", "rsa", "-in", str(self.key), "-noout", "-modulus").decode().strip().split("=")[1]
        keys = json.dumps({"keys": [{"kty": "RSA", "kid": "k", "alg": "RS256", "use": "sig",
                                     "n": b64(bytes.fromhex(modulus)), "e": "AQAB"}]}).encode()

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(keys)

            def log_message(self, *args):
                pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def token(self, groups):
        head = b64(json.dumps({"alg": "RS256", "kid": "k"}).encode())
        claims = b64(json.dumps({"iss": self.url, "aud": "mcp", "sub": "u-1", "groups": groups,
                                 "exp": int(time.time()) + 600}).encode())
        signature = run("openssl", "dgst", "-sha256", "-sign", str(self.key), input=f"{head}.{claims}".encode())
        return f"{head}.{claims}.{b64(signature)}"


class Graph(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not IMAGE:
            raise RuntimeError("NEO4J_TEST_IMAGE is not set; run make test-knowledge")
        temporary = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temporary.cleanup)
        cls.work = pathlib.Path(temporary.name)
        cls.issuer = Issuer(cls.work)
        cls.addClassCleanup(cls.issuer.server.shutdown)
        cls.neo4j = cls.start_neo4j()
        cls.write_sources()
        cls.build()
        cls.server = cls.start_server()

    @classmethod
    def start_neo4j(cls):
        conf = cls.work / "conf"
        conf.mkdir()
        archive = run("docker", "run", "--rm", "--entrypoint", "tar", IMAGE, "-C", "/var/lib/neo4j/conf", "-c", ".")
        run("tar", "-x", "-C", str(conf), input=archive)
        # The container user is not the user of this test.
        conf.chmod(0o777)
        for file in conf.iterdir():
            file.chmod(0o666)
        cls.work.chmod(0o755)
        # The same restrictions as the StatefulSet of platform/data/neo4j.
        container = run(
            "docker", "run", "-d", "--rm", "--user", "7474:7474", "--read-only", "--cap-drop", "ALL",
            "--security-opt", "no-new-privileges", "--tmpfs", "/data:uid=7474,gid=7474",
            "--tmpfs", "/logs:uid=7474,gid=7474", "--tmpfs", "/tmp:exec,mode=1777",
            "--tmpfs", "/var/lib/neo4j/run:uid=7474,gid=7474", "-v", f"{conf}:/var/lib/neo4j/conf",
            "-e", f"NEO4J_AUTH=neo4j/{PASSWORD}", "-p", "127.0.0.1::7474", IMAGE).decode().strip()
        cls.addClassCleanup(run, "docker", "stop", container)
        url = "http://" + run("docker", "port", container, "7474/tcp").decode().splitlines()[0]
        for _ in range(90):
            with contextlib.suppress(OSError):
                if request(url)[0] == 200:
                    return url
            time.sleep(1)
        raise RuntimeError("Neo4j did not start:\n" + run("docker", "logs", container).decode()[-3000:])

    @classmethod
    def write_sources(cls, repositories=REPOSITORIES):
        sources = []
        for name, owner, groups, files in repositories:
            folder = cls.work / "sources" / name
            folder.mkdir(parents=True, exist_ok=True)
            for file, content in files.items():
                (folder / file).write_text(content, encoding="utf-8")
            sources.append({"name": name, "type": "files", "root": str(folder), "groups": groups,
                            "owner": owner, "service": name})
        for name, (groups, records) in RECORDS.items():
            folder = cls.work / "sources" / name
            folder.mkdir(parents=True, exist_ok=True)
            (folder / "export.json").write_text(json.dumps({"records": records}), encoding="utf-8")
            sources.append({"name": name, "type": "files", "root": str(folder), "groups": groups, "records": True})
        (cls.work / "sources.json").write_text(json.dumps({"sources": sources}), encoding="utf-8")

    @classmethod
    def environment(cls):
        return {**os.environ, "NEO4J_URL": cls.neo4j, "NEO4J_USER": "neo4j", "NEO4J_PASSWORD": PASSWORD,
                "NO_PROXY": "127.0.0.1,localhost", "no_proxy": "127.0.0.1,localhost"}

    @classmethod
    def build(cls):
        run("go", "-C", str(ROOT / "apps" / "indexer"), "run", "./cmd", "graph-once",
            env={**cls.environment(), "INDEXER_CONFIG": str(cls.work / "sources.json")})

    @classmethod
    def start_server(cls):
        binary = cls.work / "graph"
        run("go", "-C", str(ROOT / "apps" / "mcp-servers"), "build", "-o", str(binary), "./cmd/graph")
        address = f"127.0.0.1:{free_port()}"
        log = (cls.work / "graph.log").open("wb")
        cls.addClassCleanup(log.close)
        process = subprocess.Popen([str(binary)], stdout=log, stderr=log, env={
            **cls.environment(), "MCP_LISTEN_ADDR": address, "MCP_OIDC_ISSUER": cls.issuer.url,
            "MCP_OIDC_JWKS_URL": cls.issuer.url, "MCP_OIDC_AUDIENCE": "mcp"})
        cls.addClassCleanup(process.wait, 20)
        cls.addClassCleanup(process.terminate)
        for _ in range(50):
            with contextlib.suppress(OSError):
                request(f"http://{address}")
                return f"http://{address}"
            time.sleep(0.2)
        raise RuntimeError("the graph server did not start: " + (cls.work / "graph.log").read_text())

    def post(self, arguments, groups):
        message = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                   "params": {"name": "query_graph", "arguments": arguments}}
        headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
        if groups is not None:
            headers["Authorization"] = "Bearer " + self.issuer.token(groups)
        return request(self.server, json.dumps(message).encode(), headers)

    def query(self, groups, **arguments):
        """Returns the answer and whether the tool failed."""
        status, body = self.post(arguments, groups)
        self.assertEqual(status, 200, body)
        data = [line[5:] for line in body.splitlines() if line.startswith("data:")]
        result = json.loads(data[-1] if data else body)["result"]
        text = result["content"][0]["text"]
        return (text, True) if result.get("isError") else (json.loads(text), False)

    def found(self, groups, **arguments):
        answer, failed = self.query(groups, **arguments)
        self.assertFalse(failed, answer)
        return {node["id"]: node for node in answer["nodes"]}, answer

    def test_known_dependencies_with_owner_teams(self):
        nodes, answer = self.found(["developers"], entity="billing-api", depth=3, relation="calls")
        self.assertEqual({k: (v["owner"], v["distance"]) for k, v in nodes.items()}, {
            "service:billing-api": ("payments", 0),
            "service:checkout": ("storefront", 1),
            "service:notifications": ("messaging", 2),
        })
        self.assertEqual(sorted((r["from"], r["relation"], r["to"]) for r in answer["relations"]), [
            ("service:checkout", "calls", "service:billing-api"),
            ("service:notifications", "calls", "service:checkout"),
        ])
        self.assertEqual(answer["owners"], ["messaging", "payments", "storefront"])
        self.assertFalse(answer["truncated"])

    def test_depth_limits_the_answer(self):
        nodes, _ = self.found(["developers"], entity="billing-api")
        self.assertEqual(sorted(nodes), ["service:billing-api", "service:checkout"])

    def test_closed_nodes_are_not_shown_counted_or_passed_through(self):
        for groups, want in ((["developers"], False), (["developers", "hr"], True)):
            nodes, answer = self.found(groups, entity="billing-api", depth=3)
            for closed in ("service:hr-payroll", "service:reporting"):
                self.assertEqual(closed in nodes, want, f"{groups} {closed}")
            if not want:
                self.assertNotIn("hr-payroll", json.dumps(answer))
                self.assertNotIn("people-it", json.dumps(answer))

    def test_closed_and_missing_entities_answer_alike(self):
        closed = self.query(["developers"], entity="hr-payroll")
        missing = self.query(["developers"], entity="no-such-service")
        self.assertEqual(closed, ("not_found", True))
        self.assertEqual(missing, closed)

    def test_business_links_follow_their_own_groups(self):
        nodes, answer = self.found(["support"], entity="Клієнт Ромашка")
        self.assertEqual(sorted(nodes), ["customer:romashka", "ticket:HD-17"])
        self.assertEqual(answer["relations"], [{"from": "ticket:HD-17", "relation": "for", "to": "customer:romashka"}])
        nodes, _ = self.found(["sales"], entity="Клієнт Ромашка")
        self.assertEqual(sorted(nodes), ["customer:romashka"])

    def test_forged_groups_are_ignored(self):
        self.assertEqual(self.query(["developers"], entity="hr-payroll", groups=["hr"]), ("not_found", True))

    def test_no_token_no_answer(self):
        self.assertEqual(self.post({"entity": "billing-api"}, None)[0], 401)

    def test_revoked_group_disappears_with_the_next_build(self):
        changed = [(n, o, ["hr"] if n == "checkout" else g, f) for n, o, g, f in REPOSITORIES]
        self.write_sources(changed)
        try:
            self.build()
            nodes, _ = self.found(["developers"], entity="billing-api", depth=3)
            self.assertEqual(sorted(nodes), ["service:billing-api"])
        finally:
            self.write_sources()
            self.build()


if __name__ == "__main__":
    unittest.main()
