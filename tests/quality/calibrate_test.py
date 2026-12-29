#!/usr/bin/env python3
"""Checks the calibration answers and the agreement script with the simulated judge."""

import collections
import json
import pathlib
import subprocess
import sys
import unittest

import calibrate
import judge

HERE = pathlib.Path(__file__).resolve().parent


def labelled(data):
    """Script of a simulated judge that repeats the labels."""
    return {e["answer"]: dict(e["labels"]) for e in data["entries"]}


class AnswersTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = calibrate.load(calibrate.ANSWERS)
        cls.entries = cls.data["entries"]
        cls.cases = calibrate.cases()

    def test_labels_are_not_presented_as_human(self):
        self.assertEqual(self.data["labeler"], "claude, not a human")

    def test_50_distinct_answers_to_judged_questions(self):
        self.assertEqual(len(self.entries), 50)
        for key in ("id", "answer"):
            self.assertEqual(len({e[key] for e in self.entries}), 50, key)
        for e in self.entries:
            with self.subTest(e["id"]):
                self.assertEqual(set(e), {"id", "question_id", "kind", "passages", "answer", "labels"})
                # Refusals never reach the judge, so only "contains" questions are calibrated.
                self.assertEqual(self.cases[e["question_id"]]["rule"]["type"], "contains")
                self.assertIn(e["kind"], ("good", "subtly-wrong", "partial", "hallucinated"))

    def test_both_departments_and_every_kind(self):
        roles = collections.Counter(self.cases[e["question_id"]]["role"] for e in self.entries)
        self.assertEqual(set(roles), {"support", "sales"})
        kinds = collections.Counter(e["kind"] for e in self.entries)
        self.assertEqual(len(kinds), 4)
        self.assertGreaterEqual(min(kinds.values()), 8)

    def test_passages_are_fragments_of_own_documents(self):
        for e in self.entries:
            with self.subTest(e["id"]):
                role = self.cases[e["question_id"]]["role"]
                documents = [p.read_text(encoding="utf-8") for p in (calibrate.DEMO / "documents" / role).glob("*.md")]
                self.assertTrue(e["passages"])
                for passage in e["passages"]:
                    self.assertTrue(any(passage in d for d in documents), passage)

    def test_table_rows_come_with_their_header(self):
        headers = {"| P": "| Пріоритет | Коли | Перша відповідь |"}
        headers |= dict.fromkeys(("| Старт", "| Команда", "| Бізнес"), "| Тариф | Користувачів | Ціна за місяць |")
        for e in self.entries:
            for start, header in headers.items():
                if any(p.startswith(start) for p in e["passages"]):
                    with self.subTest(e["id"]):
                        self.assertIn(header, e["passages"])

    def test_labels_have_enough_of_both_values(self):
        for criterion in judge.CRITERIA:
            with self.subTest(criterion):
                values = collections.Counter(e["labels"][criterion] for e in self.entries)
                self.assertEqual(set(values), {"yes", "no"})
                self.assertGreaterEqual(min(values.values()), 10)
        for e in self.entries:
            with self.subTest(e["id"]):
                self.assertEqual(set(e["labels"]), set(judge.CRITERIA))
                self.assertEqual(e["kind"] == "good", set(e["labels"].values()) == {"yes"})

    def test_grounded_and_correct_are_told_apart(self):
        pairs = {(e["labels"]["grounded"], e["labels"]["correct"]) for e in self.entries}
        self.assertLessEqual({("yes", "no"), ("no", "yes")}, pairs)


class AgreementTest(unittest.TestCase):
    def setUp(self):
        self.data = calibrate.load(calibrate.ANSWERS)
        self.cases = calibrate.cases()

    def test_judge_that_repeats_the_labels_agrees_fully(self):
        agreed, differ = calibrate.calibrate(self.data, judge.simulated(labelled(self.data)), self.cases)
        self.assertEqual(agreed, dict.fromkeys(judge.CRITERIA, 50))
        self.assertEqual(differ, dict.fromkeys(judge.CRITERIA, []))

    def test_each_disagreement_is_counted_for_its_criterion(self):
        script = labelled(self.data)
        flip = {"yes": "no", "no": "yes"}
        first, second = self.data["entries"][:2]
        script[first["answer"]]["grounded"] = flip[first["labels"]["grounded"]]
        for e in (first, second):
            script[e["answer"]]["complete"] = flip[e["labels"]["complete"]]
        agreed, differ = calibrate.calibrate(self.data, judge.simulated(script), self.cases)
        self.assertEqual(agreed, {"grounded": 49, "correct": 50, "complete": 48})
        self.assertEqual(differ, {"grounded": [first["id"]], "correct": [], "complete": [first["id"], second["id"]]})
        report = calibrate.report(self.data, agreed, differ, judge.identity(), measured=True)
        for line in ("grounded: 49/50 (98.0%)", "correct: 50/50 (100.0%)", "complete: 48/50 (96.0%)", "claude, not a human"):
            self.assertIn(line, report)
        for e in self.data["entries"]:
            self.assertNotIn(e["answer"], report)

    def test_judge_receives_question_reference_passages_and_answer(self):
        seen = []

        def ask(conversation):
            seen.append(json.loads(conversation[-1]["content"]))
            return judge.simulated()(conversation)

        calibrate.calibrate(self.data, ask, self.cases)
        self.assertEqual(len(seen), 50 * judge.RUNS)
        entry = self.data["entries"][0]
        case = self.cases[entry["question_id"]]
        self.assertEqual(seen[0], {"question": case["question"], "reference": case["reference"], "passages": entry["passages"], "answer": entry["answer"]})

    def test_unusable_reply_stops_the_run(self):
        with self.assertRaises(judge.JudgeError):
            calibrate.calibrate(self.data, lambda _: "maybe", self.cases)


def yes_judge(conversation):
    return judge.simulated()(conversation)


def broken_judge(_):
    return "CANARY-REPLY"


class CommandTest(unittest.TestCase):
    def run_script(self, *args):
        return subprocess.run([sys.executable, "-B", str(HERE / "calibrate.py"), *args], capture_output=True, text=True, cwd=HERE)

    def test_simulated_run_is_marked_as_not_a_measurement(self):
        done = self.run_script("--simulated")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("SIMULATED", done.stdout)
        self.assertIn("simulated-judge", done.stdout)
        self.assertNotIn(judge.MODEL, done.stdout)

    def test_model_call_is_plugged_in_by_name(self):
        done = self.run_script("--judge", "calibrate_test:yes_judge", "--model", "some-judge", "--version", "7")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("some-judge, version 7", done.stdout)
        self.assertNotIn("SIMULATED", done.stdout)

    def test_unusable_reply_is_an_error_without_the_reply_text(self):
        done = self.run_script("--judge", "calibrate_test:broken_judge", "--model", "some-judge", "--version", "7")
        self.assertEqual(done.returncode, 2)
        self.assertNotIn("CANARY-REPLY", done.stdout + done.stderr)
        self.assertNotIn("Traceback", done.stderr)

    def test_a_plugged_in_judge_must_be_named(self):
        for extra in ((), ("--model", "some-judge"), ("--version", "7")):
            with self.subTest(extra):
                done = self.run_script("--judge", "calibrate_test:yes_judge", *extra)
                self.assertEqual(done.returncode, 2)
                self.assertEqual(done.stdout, "")
        self.assertEqual(self.run_script("--simulated", "--model", "some-judge", "--version", "7").returncode, 2)

    def test_a_judge_must_be_chosen(self):
        self.assertEqual(self.run_script().returncode, 2)


if __name__ == "__main__":
    unittest.main()
