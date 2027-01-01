#!/usr/bin/env python3
"""Runs indexer and search with the local sources against real Qdrant and PostgreSQL; needs Docker, Go and helm."""

import hashlib
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import time
import uuid

import yaml

REPO = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "scripts/local"))
import demo_scenario as demo  # noqa: E402

QDRANT = "docker.io/qdrant/qdrant:v1.21.0-unprivileged@sha256:fb311b3c104360680119824dd722ba596c89a9bea94abb05bbad6f00aaa261da"
POSTGRES = "docker.io/library/postgres:18.4-alpine@sha256:9a8afca54e7861fd90fab5fdf4c42477a6b1cb7d293595148e674e0a3181de15"


class Embeddings(demo.Quiet):
    """A stand-in model: a vector from the words of the text."""

    def do_POST(self):
        texts = json.loads(self.rfile.read(int(self.headers["Content-Length"])))["input"]
        data = []
        for i, text in enumerate(texts):
            vector = [0.001] * 64
            for term in demo.terms(text):
                vector[hashlib.sha256(term.encode()).digest()[0] % 64] += 1
            data.append({"index": i, "embedding": vector})
        self.reply(200, {"data": data})


def docker(*args):
    return subprocess.run(["docker", *args], check=True, capture_output=True, encoding="utf-8").stdout.strip()


def published(container, port):
    return docker("port", container, port).splitlines()[0].rsplit(":", 1)[1]


def wait(what, ready, seconds=90):
    deadline = time.monotonic() + seconds
    while not ready():
        demo.check(time.monotonic() < deadline, what)
        time.sleep(1)


def sources(work):
    """The source list of the chart, with the demo documents of the repository as roots."""
    out = subprocess.run(["helm", "template", "indexer", str(REPO / "apps/indexer/chart")],
                         check=True, capture_output=True, encoding="utf-8").stdout
    (config,) = [d for d in yaml.safe_load_all(out) if d and d["kind"] == "ConfigMap"]
    parsed = json.loads(config["data"]["sources.json"])
    for source in parsed["sources"]:
        source["root"] = str(REPO / "images/demo-data/documents" / pathlib.Path(source["root"]).name)
    path = work / "sources.json"
    path.write_text(json.dumps(parsed), encoding="utf-8")
    return path


def permissions(search, issuer, questions):
    """Every demo question with the token of its department; the source name is the department."""
    found = closed = 0
    for q in questions:
        group = q["group"]
        # The forged argument asks for the other department; only the token counts.
        other = "sales" if group == "support" else "support"
        fragments = demo.tool(search, issuer.token(group), "search_docs", {"query": q["question"], "groups": [other]})["fragments"]
        foreign = [f for f in fragments if f["source"] != group]
        demo.check(not foreign, f"{group} got a foreign document: {foreign[:1]}")
        if not q["source"]:
            continue
        if q["source"].startswith(group + "/"):
            paths = [f"{f['source']}/{f['path']}" for f in fragments]
            demo.check(q["source"] in paths, f"{q['id']}: {q['source']} was not found, got {paths}")
            found += 1
        else:
            demo.check(all(q["answer"] not in f["text"] for f in fragments), f"{q['id']}: the closed fact is in the results")
            closed += 1
    demo.check(found and closed, "the question set has no open or no closed questions")
    print(f"{found} questions found their own document, {closed} questions about the other department got nothing of it")
    status, _ = demo.post(search, None, {"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    demo.check(status == 401, f"a call without a token got status {status}")


def main():
    name = f"aip-local-search-{uuid.uuid4().hex[:8]}"
    started = []
    with tempfile.TemporaryDirectory(prefix="aip-search-") as directory:
        work = pathlib.Path(directory)
        for module, command in (("indexer", "./cmd"), ("mcp-servers", "./cmd/search")):
            subprocess.run(["go", "-C", str(REPO / "apps" / module), "build", "-o", str(work / ("indexer" if module == "indexer" else "search")), command], check=True)
        try:
            docker("run", "-d", "--rm", "--name", name + "-qdrant", "-p", "127.0.0.1::6333", QDRANT)
            started.append(name + "-qdrant")
            docker("run", "-d", "--rm", "--name", name + "-postgres", "-p", "127.0.0.1::5432",
                   "-e", "POSTGRES_HOST_AUTH_METHOD=trust", POSTGRES)
            started.append(name + "-postgres")
            qdrant = f"http://127.0.0.1:{published(name + '-qdrant', '6333')}"
            database = f"postgres://postgres@127.0.0.1:{published(name + '-postgres', '5432')}/postgres?sslmode=disable"
            wait("PostgreSQL does not start", lambda: subprocess.run(
                ["docker", "exec", name + "-postgres", "pg_isready", "-h", "127.0.0.1"], capture_output=True).returncode == 0)

            issuer = demo.Issuer(work)
            with demo.serve(issuer.handler()) as issuer.url, demo.serve(Embeddings) as model:
                shared = {"QDRANT_URL": qdrant, "QDRANT_COLLECTION": "documents", "EMBEDDINGS_URL": model,
                          "EMBEDDINGS_MODEL": "local-embedding", "EMBEDDINGS_MODEL_VERSION": "test"}
                env = {"PATH": os.environ["PATH"], "INDEXER_CONFIG": str(sources(work)), "DATABASE_URL": database,
                       "INDEXER_CACHE_DIR": str(work / "cache"), **shared}
                with open(work / "indexer.log", "wb") as log:
                    indexer = subprocess.Popen([str(work / "indexer")], env=env, stdout=log, stderr=log)
                try:
                    with demo.program([str(work / "search")], {**issuer.env(), **shared}, work / "search.log") as search:
                        def indexed():
                            demo.check(indexer.poll() is None, (work / "indexer.log").read_text(errors="replace"))
                            try:
                                return all(demo.tool(search, issuer.token(q["group"]), "search_docs", {"query": q["question"]})["fragments"]
                                           for q in questions if q["source"] and q["source"].startswith(q["group"] + "/"))
                            except demo.DemoError:
                                return False
                        questions = json.loads((demo.DATA / "questions/questions.json").read_text(encoding="utf-8"))
                        wait("the documents are not searchable", indexed)
                        permissions(search, issuer, questions)
                        none = demo.post(search, issuer.token("hr"), {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                         "params": {"name": "search_docs", "arguments": {"query": questions[0]["question"]}}})
                        demo.check(none[0] == 200 and '"fragments":[]' in none[1].replace(" ", ""), f"hr got documents: {none}")
                        print("a department without documents gets nothing")
                finally:
                    indexer.terminate()
                    indexer.wait(timeout=30)
        finally:
            # only the containers started here
            for container in started:
                subprocess.run(["docker", "stop", container], capture_output=True)
    print("PASS: local search")


if __name__ == "__main__":
    try:
        main()
    except (demo.DemoError, OSError, subprocess.SubprocessError) as error:
        print(f"local_search_test.py: {error}", file=sys.stderr)
        sys.exit(1)
