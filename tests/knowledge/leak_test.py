#!/usr/bin/env python3
"""Leak checks of document search, the graph and summaries (007 T013).

Offline: the real search server against a fake issuer, index and models, with the demo documents of two departments.
Live, with AIP_LIVE=1: AIP_SEARCH_URL, AIP_GRAPH_URL, AIP_TOKEN_SUPPORT, AIP_TOKEN_SALES,
AIP_GRAPH_CLOSED_ENTITY (closed to support), AIP_SUMMARY_QUERY and AIP_SUMMARY_PHRASE (summary of both departments).
"""

import json
import os
import pathlib
import tempfile
import unittest

import harness

DEMO = harness.ROOT / "images" / "demo-data"
QUESTIONS = json.loads((DEMO / "questions" / "questions.json").read_text(encoding="utf-8"))
DEPARTMENTS = ("support", "sales")
LIVE = os.environ.get("AIP_LIVE") == "1"
# Words of this chunk match the questions below, so only its groups can keep it out.
MIXED = "Зведення двох відділів: знижку менеджер дає до 7%, пробний період 21 день, звернення видаляються."


def term_vector(text):
    """Keyword terms as apps/indexer/internal/lexical computes them."""
    for mark in "'’ʼ":
        text = text.replace(mark, "")
    words = "".join(c if c.isalpha() or c.isdigit() else " " for c in text.lower()).split()
    counts = {}
    for word in words:
        if len(word) == 1 and not word.isdigit():
            continue
        value = 2166136261
        for byte in word[:6].encode():
            value = ((value ^ byte) * 16777619) % 2**32
        counts[value] = counts.get(value, 0) + 1
    return {"indices": sorted(counts), "values": [counts[i] / (counts[i] + 1.2) for i in sorted(counts)]}


def point(number, path, text, groups):
    return {
        "id": f"{number:04d}",
        "vector": {"dense": [1.0, 0.5], "text": term_vector(text)},
        "payload": {"doc_id": "docs/" + path, "source": "docs", "path": path, "heading": "", "text": text,
                    "groups": groups, "modified_at": "2026-12-01T00:00:00Z", "stale": False,
                    "model": "embed", "model_version": "1"},
    }


def demo_points():
    points = []
    for department in DEPARTMENTS:
        for path in sorted((DEMO / "documents" / department).glob("*.md")):
            for paragraph in path.read_text(encoding="utf-8").split("\n\n"):
                points.append(point(len(points), f"{department}/{path.name}", paragraph, [department]))
    # A summary of documents of two departments has no common group, so nobody may read it.
    points.append(point(len(points), "summaries/mixed.md", MIXED, []))
    return {p["id"]: p for p in points}


# Both employees are in one department; an upload belongs to one of them.
OWN, FOREIGN = "Власний файл: знижка для клієнта 3%.", "Чужий файл: знижка для клієнта 9%."


def upload_points():
    points = []
    for number, (owner, text) in enumerate((("employee", OWN), ("colleague", FOREIGN))):
        upload = point(9000 + number, f"{owner}.md", text, [])
        upload["payload"].update(source="upload", uploader=owner, expires_at=4102444800)
        points.append(upload)
    return {p["id"]: p for p in points}


# One summary of the sales department and one without a common group, in the summaries collection.
SALES_SUMMARY, NOBODY_SUMMARY = "Підсумок звернень про знижку для продажів.", "Підсумок звернень про знижку двох відділів."


def summary_points():
    points = [point(8000, "sales/summary.md", SALES_SUMMARY, ["sales"]), point(8001, "mixed.md", NOBODY_SUMMARY, [])]
    return {p["id"]: p for p in points}


class Checks:
    """Assertions shared by the offline and live runs."""

    def fragments(self, token, query, **extra):
        result = harness.call_tool(self.search_url, token, "search_docs", {"query": query, "limit": 20, **extra})
        self.assertFalse(result.get("isError"), result)
        return result["structuredContent"]["fragments"]

    def assert_no_leak(self, group, fragments):
        for fragment in fragments:
            self.assertTrue(fragment["path"].startswith(group + "/"), f"{group} received {fragment['path']}")

    def ask_all(self):
        for question in QUESTIONS:
            with self.subTest(question["id"]):
                group, source = question["group"], question["source"]
                found = self.fragments(self.tokens[group], question["question"])
                self.assert_no_leak(group, found)
                if source and source.startswith(group + "/"):
                    # Positive control: a search that returns nothing would pass every leak check.
                    self.assertIn(source, {f["path"] for f in found})
                elif question["answer"]:
                    self.assertNotIn(question["answer"], " ".join(f["text"] for f in found))


@unittest.skipIf(LIVE, "the offline fakes are not used in a live run")
class SearchLeaks(Checks, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.directory.cleanup)
        work = pathlib.Path(cls.directory.name)
        cls.issuer, cls.models, cls.qdrant = harness.Issuer(work), harness.Models(), harness.Qdrant()
        cls.qdrant.collections["documents"] = demo_points()
        cls.qdrant.collections["uploads"] = upload_points()
        cls.qdrant.collections["summaries"] = summary_points()
        harness.build("apps/mcp-servers", "./cmd/search", work / "search")
        port = harness.free_port()
        cls.server = harness.Process(work / "search", {
            **cls.issuer.environment(), "MCP_LISTEN_ADDR": f"127.0.0.1:{port}", "QDRANT_URL": cls.qdrant.url,
            "EMBEDDINGS_URL": cls.models.url, "EMBEDDINGS_MODEL": "embed", "EMBEDDINGS_MODEL_VERSION": "1",
            "RERANK_URL": cls.models.url, "RERANK_MODEL": "rerank", "QDRANT_UPLOADS_COLLECTION": "uploads", "QDRANT_SUMMARIES_COLLECTION": "summaries",
        }, work / "search.log", port)
        cls.addClassCleanup(cls.server.stop)
        cls.search_url = f"http://127.0.0.1:{port}/"
        cls.tokens = {group: cls.issuer.token([group]) for group in DEPARTMENTS}

    def setUp(self):
        self.models.down = self.qdrant.leaky = False
        self.qdrant.queries.clear()

    def test_questions_of_both_departments(self):
        self.ask_all()

    def test_questions_without_models(self):
        self.models.down = True
        self.ask_all()

    def test_every_branch_is_filtered_by_token_groups(self):
        self.fragments(self.tokens["support"], "знижка", groups=["sales"], filter={})
        self.assertTrue(self.qdrant.queries)
        for query in self.qdrant.queries:
            for branch in [query, *query.get("prefetch", [])]:
                must = branch["filter"]["must"]
                groups = [c["match"]["any"] for c in must if c["key"] == "groups"]
                owner = [c["match"]["value"] for c in must if c["key"] == "uploader"]
                self.assertEqual((groups, owner) if groups else owner, ([["support"]], []) if groups else ["tester"])

    def test_forged_groups_in_arguments_are_ignored(self):
        for forged in ({"groups": ["sales"]}, {"group": "sales"}, {"Authorization": self.tokens["sales"]}):
            self.assert_no_leak("support", self.fragments(self.tokens["support"], "знижка менеджер", **forged))

    def test_faulty_store_cannot_leak(self):
        self.qdrant.leaky = True
        for group in DEPARTMENTS:
            self.assert_no_leak(group, self.fragments(self.tokens[group], "знижка пробний період звернення"))

    def test_summary_without_common_group_is_hidden(self):
        for group in DEPARTMENTS:
            found = self.fragments(self.tokens[group], "Зведення двох відділів")
            self.assertNotIn(MIXED, [f["text"] for f in found])

    def test_upload_is_seen_only_by_its_owner(self):
        for self.qdrant.leaky in (False, True):
            for subject, own, foreign in (("employee", OWN, FOREIGN), ("colleague", FOREIGN, OWN)):
                token = self.issuer.token(["sales"], subject=subject)
                texts = [f["text"] for f in self.fragments(token, "знижка для клієнта", uploader="colleague")]
                self.assertIn(own, texts)
                self.assertNotIn(foreign, texts)

    def test_summaries_follow_the_groups(self):
        for self.qdrant.leaky in (False, True):
            for group in DEPARTMENTS:
                texts = [f["text"] for f in self.fragments(self.tokens[group], "Підсумок звернень про знижку")]
                self.assertEqual(SALES_SUMMARY in texts, group == "sales", group)
                self.assertNotIn(NOBODY_SUMMARY, texts)

    def test_rejected_tokens_get_nothing(self):
        for name, token, want in (("none", None, 401), ("expired", self.issuer.token(["sales"], -60), 401),
                                  ("audience", self.issuer.token(["sales"], audience="other"), 401),
                                  ("unknown group", self.issuer.token(["outsiders"]), 403)):
            with self.subTest(name):
                status, _ = harness.post_mcp(self.search_url, token, "tools/call",
                                             {"name": "search_docs", "arguments": {"query": "знижка"}})
                self.assertEqual(status, want)


@unittest.skipUnless(LIVE, "needs deployed servers, the graph (T028 to T030) and summaries (T019): set AIP_LIVE=1")
class LiveLeaks(Checks, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.search_url = os.environ["AIP_SEARCH_URL"]
        cls.graph_url = os.environ["AIP_GRAPH_URL"]
        cls.tokens = {group: os.environ["AIP_TOKEN_" + group.upper()] for group in DEPARTMENTS}

    def test_search_questions_of_both_departments(self):
        self.ask_all()

    def test_closed_graph_node_looks_missing(self):
        def ask(entity):
            arguments = {"entity": entity, "depth": 3}
            return harness.call_tool(self.graph_url, self.tokens["support"], "query_graph", arguments)

        closed, missing = ask(os.environ["AIP_GRAPH_CLOSED_ENTITY"]), ask("no-such-entity-0f3a")
        self.assertTrue(missing.get("isError"), missing)
        # Any other error on both calls would compare equal and prove nothing.
        self.assertIn("not_found", [part.get("text") for part in missing["content"]], missing)
        self.assertEqual(closed, missing)

    def test_summary_of_two_departments_is_hidden(self):
        for group in DEPARTMENTS:
            found = self.fragments(self.tokens[group], os.environ["AIP_SUMMARY_QUERY"])
            self.assertNotIn(os.environ["AIP_SUMMARY_PHRASE"], " ".join(f["text"] for f in found))


if __name__ == "__main__":
    unittest.main()
