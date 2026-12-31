#!/usr/bin/env python3
"""Index freshness and switching without downtime (007 T021, US3).

Runs the real indexer and search programs; only the models are fake.
Needs INDEXER_TEST_DATABASE_URL (PostgreSQL where the test creates databases) and psql on PATH.
QDRANT_TEST_URL uses a real Qdrant; without it an in-memory fake answers.
"""

import json
import os
import pathlib
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.parse
import uuid

import harness

DATABASE = os.environ.get("INDEXER_TEST_DATABASE_URL")
QDRANT = os.environ.get("QDRANT_TEST_URL")
DEMO = harness.ROOT / "images" / "demo-data"
DEADLINE = 300  # US3.1 and US3.4: five minutes


@unittest.skipUnless(DATABASE and shutil.which("psql"), "needs INDEXER_TEST_DATABASE_URL and psql")
class Index(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.directory.cleanup)
        cls.work = pathlib.Path(cls.directory.name)
        cls.run_id = uuid.uuid4().hex[:8]
        cls.issuer, cls.models = harness.Issuer(cls.work), harness.Models()
        cls.qdrant_url = QDRANT or harness.Qdrant().url
        cls.alias = f"documents_{cls.run_id}"
        harness.build("apps/indexer", "./cmd", cls.work / "indexer")
        harness.build("apps/mcp-servers", "./cmd/search", cls.work / "search")
        cls.documents = cls.work / "documents"
        shutil.copytree(DEMO / "documents", cls.documents)
        questions = [
            {"question": q["question"], "groups": [q["group"]], "source": "docs", "path": q["source"]}
            for q in json.loads((DEMO / "questions" / "questions.json").read_text(encoding="utf-8"))
            if q["source"] and q["source"].startswith(q["group"] + "/")
        ]
        cls.questions = cls.work / "questions.json"
        cls.questions.write_text(json.dumps(questions, ensure_ascii=False), encoding="utf-8")
        port = harness.free_port()
        server = harness.Process(cls.work / "search", {
            **cls.issuer.environment(), "MCP_LISTEN_ADDR": f"127.0.0.1:{port}", "QDRANT_URL": cls.qdrant_url,
            "QDRANT_COLLECTION": cls.alias, "EMBEDDINGS_URL": cls.models.url, "EMBEDDINGS_MODEL": "embed",
            "EMBEDDINGS_MODEL_VERSION": "1", "RERANK_URL": cls.models.url, "RERANK_MODEL": "rerank",
        }, cls.work / "search.log", port)
        cls.addClassCleanup(server.stop)
        cls.search_url = f"http://127.0.0.1:{port}/"
        cls.token = cls.issuer.token(["support"], 3600)
        cls.databases = {}

    @classmethod
    def database(cls, name):
        """Each index version keeps its queue and state in its own database."""
        if name not in cls.databases:
            full = f"ix_{cls.run_id}_{name}"
            subprocess.run(["psql", DATABASE, "-qc", f"CREATE DATABASE {full}"], check=True)
            cls.addClassCleanup(subprocess.run, ["psql", DATABASE, "-qc", f"DROP DATABASE {full} WITH (FORCE)"])
            url = urllib.parse.urlsplit(DATABASE)
            cls.databases[name] = urllib.parse.urlunsplit(url._replace(path="/" + full))
        return cls.databases[name]

    @classmethod
    def environment(cls, version, documents):
        config = cls.work / f"{version}.json"
        config.write_text(json.dumps({"sources": [{"name": "docs", "type": "files", "root": str(documents),
                                                   "path_groups": {"support/": ["support"], "sales/": ["sales"]}}]}))
        return {"INDEXER_CONFIG": str(config), "DATABASE_URL": cls.database(version), "QDRANT_URL": cls.qdrant_url,
                "QDRANT_COLLECTION": f"{cls.alias}_{version}", "EMBEDDINGS_URL": cls.models.url,
                "EMBEDDINGS_MODEL": "embed", "EMBEDDINGS_MODEL_VERSION": "1",
                "INDEXER_CACHE_DIR": str(cls.work / f"cache-{version}")}

    @classmethod
    def indexer(cls, version, documents):
        process = harness.Process(cls.work / "indexer", cls.environment(version, documents), cls.work / f"{version}.log")
        cls.addClassCleanup(process.stop)
        return process

    def versions(self, *arguments):
        environment = {"DATABASE_URL": self.database("state"), "QDRANT_URL": self.qdrant_url,
                       "QDRANT_ALIAS": self.alias, "EMBEDDINGS_URL": self.models.url,
                       "VERSIONS_QUESTIONS": str(self.questions), "PATH": os.environ["PATH"]}
        return subprocess.run([str(self.work / "indexer"), "versions", *arguments], env=environment,
                              capture_output=True, text=True, timeout=120)

    def texts(self, query):
        result = harness.call_tool(self.search_url, self.token, "search_docs", {"query": query, "limit": 20})
        self.assertFalse(result.get("isError"), result)
        return " ".join(f["text"] for f in result["structuredContent"]["fragments"])

    def wait(self, what, condition):
        start = time.time()
        while time.time() - start < DEADLINE:
            if condition():
                print(f"\n{what}: {time.time() - start:.0f} s", flush=True)
                return
            time.sleep(1)
        self.fail(f"{what}: not within {DEADLINE} s")

    def assert_switched(self, version):
        done = self.versions("switch", f"{self.alias}_{version}")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

    def test_update_and_switch_without_downtime(self):
        temporary = self.documents / "support" / "temporary.md"
        temporary.write_text("# Тимчасове\n\nОрхідея цвіте у вівторок.\n", encoding="utf-8")
        first = self.indexer("v1", self.documents)
        time.sleep(5)
        self.assert_switched("v1")
        self.assertIn("щонеділі з 02:00 до 04:00", self.texts("планові роботи"))

        changed = self.documents / "support" / "maintenance-window.md"
        changed.write_text("# Планові роботи\n\nПланові роботи проводяться щосуботи з 23:00.\n", encoding="utf-8")
        removed = self.documents / "support" / "password-reset.md"
        removed.unlink()
        self.wait("changed document", lambda: "щосуботи з 23:00" in self.texts("планові роботи"))
        self.wait("removed text", lambda: "Воно діє 20 хвилин" not in self.texts("скидання пароля")
                  and "щонеділі з 02:00" not in self.texts("планові роботи"))
        shutil.copy(DEMO / "documents" / "support" / "password-reset.md", removed)
        self.wait("restored document", lambda: "Воно діє 20 хвилин" in self.texts("скидання пароля"))

        failures, answers, stop = [], [], threading.Event()

        def ask():
            while not stop.is_set():
                try:
                    answers.append("щосуботи з 23:00" in self.texts("планові роботи"))
                except Exception as error:  # every failed request is downtime
                    failures.append(repr(error))
                time.sleep(0.05)

        asking = threading.Thread(target=ask)
        asking.start()
        try:
            self.indexer("v2", self.documents)
            time.sleep(5)
            self.assert_switched("v2")

            worse = self.work / "worse"
            shutil.copytree(self.documents / "sales", worse / "sales")
            (worse / "support").mkdir()
            (worse / "support" / "other.md").write_text("# Інше\n\nНічого корисного.\n", encoding="utf-8")
            self.indexer("v3", worse)
            time.sleep(5)
            refused = self.versions("switch", f"{self.alias}_v3")
            self.assertNotEqual(refused.returncode, 0, refused.stdout)
            self.assertIn("worse", refused.stderr)

            checked = self.versions("check")
            self.assertEqual(checked.returncode, 0, checked.stdout + checked.stderr)
            # A previous version that is no longer updated must not bring a deleted document back.
            first.stop()
            temporary.unlink()
            self.wait("deleted during the outage", lambda: "Орхідея" not in self.texts("орхідея"))
            stale = self.versions("rollback")
            self.assertNotEqual(stale.returncode, 0, stale.stdout + stale.stderr)
            self.assertIn("readable more widely", stale.stderr)
            self.assertNotIn("Орхідея", self.texts("орхідея"))
            self.indexer("v1", self.documents)
            self.wait("rollback once the previous version caught up", lambda: self.versions("rollback").returncode == 0)
            self.assertNotIn("Орхідея", self.texts("орхідея"))
            again = self.versions("rollback")
            self.assertNotEqual(again.returncode, 0, again.stdout)
        finally:
            stop.set()
            asking.join()
        self.assertEqual(failures, [])
        self.assertTrue(answers and all(answers), f"{answers.count(False)} of {len(answers)} answers lacked the text")
        print(f"\nrequests during rebuild and switching: {len(answers)}", flush=True)


if __name__ == "__main__":
    unittest.main()
