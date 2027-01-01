#!/usr/bin/env python3
"""Checks the run that produces one result file and the Argo workflow that starts it."""

import json
import pathlib
import unittest

import yaml
from jsonschema import Draft202012Validator

import grading
import judge
import run
# Runs with make test-release without a Makefile line of its own.
from assistant_test import AssistantTest, AssistantWiringTest  # noqa: F401

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[1]
SCHEMA = json.loads((HERE / "result.schema.json").read_text(encoding="utf-8"))
META = {"run_id": "test-run", "change": "model", "versions": {"model": "m1", "prompt": "p1", "index": "i1"}, "finished_at": "2026-12-30T00:00:00Z"}


class RunTest(unittest.TestCase):
    def setUp(self):
        self.sets = run.load_sets()
        self.judged = []

    def result(self, overrides=None):
        client = run.scripted(self.sets, overrides or {})
        ask = judge.simulated()

        def counting(conversation):
            self.judged.append(conversation)
            return ask(conversation)

        return run.build(self.sets, client, counting, judge.identity(), {"ttft-p95": 1000}, META)

    def test_result_matches_the_schema(self):
        result = self.result()
        Draft202012Validator(SCHEMA).validate(result)
        self.assertEqual({q["score_percent"] for q in result["quality"]}, {100})
        self.assertTrue(result["retrieval"])
        self.assertTrue(all(r["found"] for r in result["retrieval"]))
        self.assertTrue(self.judged)

    def test_a_wrong_answer_is_recorded_without_its_text(self):
        result = self.result({"code-01": "very wrong"})
        self.assertIn({"question_id": "code-01", "role": "development", "reason": grading.MISMATCH}, result["failures"])
        self.assertNotIn("very wrong", json.dumps(result))

    def test_every_question_gets_the_set_instruction(self):
        seen = []
        client = run.scripted(self.sets, {})

        def recording(role, question_id, prompt, search):
            seen.append(prompt)
            return client(role, question_id, prompt, search)

        run.build(self.sets, recording, judge.simulated(), judge.identity(), {"ttft-p95": 1000}, META)
        self.assertEqual(len(seen), sum(len(s["questions"]) for s in self.sets))
        self.assertTrue(all(self.sets[0]["instruction"] in p for p in seen[:len(self.sets[0]["questions"])]))


class WorkflowTest(unittest.TestCase):
    def test_model_tests_runs_both_checks_from_main(self):
        text = (ROOT / "platform" / "automation" / "model-tests" / "workflow.yaml").read_text(encoding="utf-8")
        (workflow,) = [d for d in yaml.safe_load_all(text) if d and d["kind"] == "WorkflowTemplate"]
        self.assertEqual(workflow["kind"], "WorkflowTemplate")
        for needle in ("tests/quality/run.py", "scripts/models/compare.py", "--client", "--judge", "refs/heads/main"):
            self.assertIn(needle, text)


if __name__ == "__main__":
    unittest.main()
