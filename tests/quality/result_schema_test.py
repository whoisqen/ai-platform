#!/usr/bin/env python3
"""Checks the test result schema on examples."""

import json
import pathlib
import unittest

from jsonschema import Draft202012Validator

HERE = pathlib.Path(__file__).resolve().parent
EXAMPLES = HERE / "examples"
# The single expected error of each invalid example: rule and location.
INVALID = {
    "free-text-name": ("pattern", "$.failures[0].question_id"),
    "missing-index-version": ("required", "$.versions"),
    "missing-set": ("required", "$.quality[0]"),
    "missing-slo-limit": ("required", "$.latency[0]"),
    "question-text-in-failure": ("additionalProperties", "$.failures[0]"),
    "score-above-100": ("maximum", "$.quality[0].score_percent"),
    "unknown-change": ("enum", "$.change"),
    "wrong-quality-threshold": ("const", "$.thresholds.max_quality_drop_pp"),
    "wrong-set-threshold": ("const", "$.thresholds.max_set_quality_drop_pp"),
    "missing-judge-prompt": ("required", "$.judge"),
    "judge-rationale": ("additionalProperties", "$.judge"),
    "missing-retrieval-result": ("required", "$.retrieval[0]"),
}


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


class ResultSchemaTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.schema = load(HERE / "result.schema.json")
        Draft202012Validator.check_schema(cls.schema)
        cls.validator = Draft202012Validator(cls.schema)

    def errors(self, path):
        return [(e.validator, e.json_path) for e in self.validator.iter_errors(load(path))]

    def test_valid_examples(self):
        paths = sorted((EXAMPLES / "valid").glob("*.json"))
        self.assertTrue(paths)
        for path in paths:
            with self.subTest(example=path.name):
                self.assertEqual(self.errors(path), [])

    def test_invalid_examples(self):
        paths = {p.stem: p for p in (EXAMPLES / "invalid").glob("*.json")}
        self.assertEqual(sorted(paths), sorted(INVALID))
        for name, path in sorted(paths.items()):
            with self.subTest(example=name):
                self.assertEqual(self.errors(path), [INVALID[name]])


if __name__ == "__main__":
    unittest.main()
