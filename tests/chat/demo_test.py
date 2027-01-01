#!/usr/bin/env python3
"""The demo of make demo (007 T043) without a cluster: chat tool calls, permissions and masking."""

import importlib.util
import json
import pathlib
import subprocess
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "local" / "demo.sh"
SCENARIO = ROOT / "scripts" / "local" / "demo_scenario.py"
BINARIES = ROOT / ".local" / "demo" / "bin"


def scenario():
    spec = importlib.util.spec_from_file_location("demo_scenario", SCENARIO)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class DemoTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.result = subprocess.run([str(SCRIPT), "offline"], capture_output=True, encoding="utf-8", timeout=600, check=False)

    def test_the_three_scenarios_pass(self):
        self.assertEqual(self.result.returncode, 0, self.result.stdout + self.result.stderr)
        for line in ("PASS: permissions", "PASS: chat", "PASS: masking", "PASS: offline demo"):
            self.assertIn(line, self.result.stdout.splitlines())

    def test_it_says_that_no_model_answers(self):
        self.assertIn("no model", self.result.stdout)

    def test_a_document_open_to_the_wrong_department_fails_the_demo(self):
        self.assertEqual(self.result.returncode, 0, "the demo must pass before a leak can be planted")
        demo = scenario()
        with self.assertRaisesRegex(demo.DemoError, "foreign document"):
            demo.run(BINARIES, groups_of=lambda department: ["support", "sales"])

    def test_the_stand_in_index_splits_words_like_the_indexer(self):
        cases = json.loads((ROOT / "apps/indexer/internal/lexical/testdata/terms.json").read_text(encoding="utf-8"))
        demo = scenario()
        for case in cases:
            self.assertEqual(demo.terms(case["text"]), case["terms"], case["text"])

    def test_make_demo_runs_the_script(self):
        out = subprocess.run(["make", "-n", "demo"], cwd=ROOT, capture_output=True, encoding="utf-8", check=True).stdout
        self.assertIn("scripts/local/demo.sh", out)

    def test_an_unknown_mode_is_refused(self):
        out = subprocess.run([str(SCRIPT), "offlin"], capture_output=True, encoding="utf-8", check=False)
        self.assertEqual(out.returncode, 2)
        self.assertIn("usage", out.stderr)


if __name__ == "__main__":
    sys.dont_write_bytecode = True
    unittest.main()
