#!/usr/bin/env python3
"""Checks the set of synthetic documents and questions without Docker."""

import json
import pathlib
import unittest

ROOT = pathlib.Path(__file__).parent
DOCUMENTS = ROOT / "documents"
GROUPS = {"support", "sales"}
FIELDS = {"id", "group", "question", "source", "answer"}


def documents():
    return {
        path.relative_to(DOCUMENTS).as_posix(): path.read_text(encoding="utf-8")
        for path in DOCUMENTS.rglob("*")
        if path.is_file()
    }


class QuestionsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.documents = documents()
        path = ROOT / "questions" / "questions.json"
        cls.questions = json.loads(path.read_text(encoding="utf-8"))

    def test_documents_are_synthetic_markdown_of_known_groups(self):
        for name, text in self.documents.items():
            with self.subTest(name):
                self.assertIn(name.split("/")[0], GROUPS)
                self.assertTrue(name.endswith(".md"))
                self.assertIn("Синтетичний документ", text)

    def test_fields_and_ids(self):
        ids = [q["id"] for q in self.questions]
        self.assertEqual(len(ids), len(set(ids)))
        for q in self.questions:
            with self.subTest(q["id"]):
                self.assertEqual(set(q), FIELDS)
                self.assertIn(q["group"], GROUPS)
                self.assertTrue(q["question"].strip())
                self.assertEqual(q["source"] is None, q["answer"] is None)

    def test_answer_is_in_source_and_nowhere_in_other_group(self):
        for q in self.questions:
            if q["source"] is None:
                continue
            with self.subTest(q["id"]):
                self.assertNotRegex(q["answer"], r"[|\n]")
                self.assertIn(q["source"], self.documents)
                self.assertIn(q["answer"], self.documents[q["source"]])
                self.assertNotIn(q["answer"], q["question"])
                owner = q["source"].split("/")[0]
                for name, text in self.documents.items():
                    if name.split("/")[0] != owner:
                        self.assertNotIn(q["answer"].casefold(), text.casefold(), name)

    def test_every_document_has_own_question(self):
        covered = {
            q["source"]
            for q in self.questions
            if q["source"] and q["source"].startswith(q["group"] + "/")
        }
        self.assertEqual(covered, set(self.documents))

    def test_each_group_has_every_kind(self):
        for group in GROUPS:
            with self.subTest(group):
                own = [q for q in self.questions if q["group"] == group]
                sources = [q["source"] for q in own]
                self.assertIn(None, sources)
                self.assertTrue(any(s and s.startswith(group + "/") for s in sources))
                self.assertTrue(any(s and not s.startswith(group + "/") for s in sources))

    def test_same_question_from_both_groups(self):
        asked = {}
        for q in self.questions:
            if q["source"]:
                asked.setdefault((q["question"], q["source"]), set()).add(q["group"])
        self.assertIn(GROUPS, asked.values())


if __name__ == "__main__":
    unittest.main()
