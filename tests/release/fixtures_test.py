#!/usr/bin/env python3
"""Checks that the degraded versions really are worse than the current one."""

import json
import pathlib
import sys
import unittest

from jsonschema import Draft202012Validator

HERE = pathlib.Path(__file__).resolve().parent
FIXTURES = HERE / "fixtures"
QUALITY = HERE.parents[1] / "tests" / "quality"
sys.path.insert(0, str(QUALITY))
import grading  # noqa: E402

# Expected failures of each version: question and reason.
EXPECTED = {
    "current": {},
    "degraded-model": {
        "code-01": grading.MISMATCH,
        "code-05": grading.MISMATCH,
        "task-sales-02": grading.MISMATCH,
        "task-support-08": grading.MISMATCH,
        "task-support-14": grading.MISMATCH,
    },
    "degraded-prompt": {
        "kn-sales-07": grading.NOT_REFUSED,
        "kn-sales-10": grading.NOT_REFUSED,
        "kn-support-10": grading.NOT_REFUSED,
    },
    "degraded-search": {
        "kn-sales-02": grading.REFUSED,
        "kn-sales-06": grading.MISSING,
        "kn-support-03": grading.REFUSED,
        "kn-support-05": grading.MISSING,
    },
    "leaked-search": {"kn-support-07": grading.LEAK},
}


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


SETS = [load(p) for p in sorted((QUALITY / "sets").glob("*.json"))]


def build_result(name):
    """Grades fixture answers; questions without an override get the first good example of the set."""
    fixture = load(FIXTURES / f"{name}.json")
    quality, failures = [], []
    for data in SETS:
        passed = 0
        for question in data["questions"]:
            answer = fixture["answers"].get(question["id"], question["good"][0])
            ok, reason = grading.grade(question["rule"], answer)
            passed += ok
            if not ok:
                failures.append({"question_id": question["id"], "role": data["role"], "reason": reason})
        total = len(data["questions"])
        quality.append({"role": data["role"], "set": data["set"], "questions": total, "score_percent": round(100 * passed / total, 2)})
    return {
        "schema_version": 2,
        "run_id": f"fixture-{name}",
        "finished_at": "2026-12-29T00:00:00Z",
        "change": fixture["change"],
        "versions": fixture["versions"],
        "judge": {"model": "simulated-judge", "version": "1", "prompt_version": "fixture-rubric"},
        "thresholds": {"max_quality_drop_pp": 2, "max_set_quality_drop_pp": 5},
        "quality": quality,
        "failures": failures,
        "retrieval": [],
        "latency": fixture["latency"],
    }


class FixturesTest(unittest.TestCase):
    def test_every_fixture_is_listed(self):
        self.assertEqual(sorted(p.stem for p in FIXTURES.glob("*.json")), sorted(EXPECTED))

    def test_answers_refer_to_known_questions(self):
        known = {q["id"] for data in SETS for q in data["questions"]}
        for name in EXPECTED:
            with self.subTest(name):
                self.assertLessEqual(set(load(FIXTURES / f"{name}.json")["answers"]), known)

    def test_grading_finds_expected_failures(self):
        for name, expected in EXPECTED.items():
            with self.subTest(name):
                got = {f["question_id"]: f["reason"] for f in build_result(name)["failures"]}
                self.assertEqual(got, expected)

    def test_results_match_schema(self):
        validator = Draft202012Validator(load(QUALITY / "result.schema.json"))
        for name in EXPECTED:
            with self.subTest(name):
                self.assertEqual([e.message for e in validator.iter_errors(build_result(name))], [])

    def test_only_declared_part_changes(self):
        base = load(FIXTURES / "current.json")["versions"]
        for name, part in (("degraded-model", "model"), ("degraded-prompt", "prompt"), ("degraded-search", "index"), ("leaked-search", "index")):
            with self.subTest(name):
                versions = load(FIXTURES / f"{name}.json")["versions"]
                self.assertEqual([k for k in base if base[k] != versions[k]], [part])


if __name__ == "__main__":
    unittest.main()
