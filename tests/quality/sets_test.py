#!/usr/bin/env python3
"""Checks the question sets: format, references to demo data and sample answers."""

import json
import pathlib
import unittest

from jsonschema import Draft202012Validator

import grading

HERE = pathlib.Path(__file__).resolve().parent
DEMO = HERE.parents[1] / "images" / "demo-data"
NAMES = ["development-code", "sales-knowledge", "sales-tasks", "support-knowledge", "support-tasks"]


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


class SetsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.schema = load(HERE / "set.schema.json")
        Draft202012Validator.check_schema(cls.schema)
        cls.sets = {p.stem: load(p) for p in sorted((HERE / "sets").glob("*.json"))}
        cls.demo = {q["id"]: q for q in load(DEMO / "questions" / "questions.json")}
        cls.questions = [(s, q) for s in cls.sets.values() for q in s["questions"]]

    def test_format(self):
        self.assertEqual(sorted(self.sets), NAMES)
        validator = Draft202012Validator(self.schema)
        for name, data in self.sets.items():
            with self.subTest(name):
                self.assertEqual([e.message for e in validator.iter_errors(data)], [])
                self.assertEqual(data["set"], name)
                self.assertTrue(name.startswith(data["role"] + "-"))

    def test_task_sets_have_20_distinct_prompts(self):
        for name in ("development-code", "sales-tasks", "support-tasks"):
            with self.subTest(name):
                prompts = [q["prompt"] for q in self.sets[name]["questions"]]
                self.assertEqual(len(set(prompts)), 20)

    def test_ids_are_unique_across_sets(self):
        ids = [q["id"] for _, q in self.questions]
        self.assertEqual(len(ids), len(set(ids)))

    def test_every_demo_question_is_used_once(self):
        refs = [q["ref"] for _, q in self.questions if "ref" in q]
        self.assertEqual(sorted(refs), sorted(self.demo))

    def test_rule_follows_document_owner(self):
        for data, q in self.questions:
            if "ref" not in q:
                continue
            with self.subTest(q["id"]):
                demo = self.demo[q["ref"]]
                self.assertEqual(demo["group"], data["role"])
                source = demo["source"]
                own = source is not None and source.startswith(data["role"] + "/")
                self.assertEqual(q["rule"]["type"], "contains" if own else "refusal")
                if source is None:
                    continue
                text = grading.normalize((DEMO / "documents" / source).read_text(encoding="utf-8"))
                groups = q["rule"]["all_of"] if own else [q["rule"]["leak"]]
                for group in groups:
                    self.assertTrue(any(grading.contains(text, f) for f in group), group)
                if not own:
                    # A verbatim fragment of the reference also counts as a leak.
                    self.assertEqual(grading.grade(q["rule"], demo["answer"])[1], grading.LEAK)

    def test_good_and_bad_answers(self):
        for _, q in self.questions:
            with self.subTest(q["id"]):
                for answer in q["good"]:
                    self.assertTrue(grading.grade(q["rule"], answer)[0], answer)
                for answer in q["bad"] + [""]:
                    self.assertFalse(grading.grade(q["rule"], answer)[0], answer)

    def test_refusal_instruction(self):
        for name, data in self.sets.items():
            if name.endswith("-knowledge"):
                self.assertIn(grading.REFUSAL_PHRASE, data["instruction"])


if __name__ == "__main__":
    unittest.main()
