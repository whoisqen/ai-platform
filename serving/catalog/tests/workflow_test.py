#!/usr/bin/env python3
"""Перевіряє .github/workflows/models.yml: тригери, права, закріплені дії та запуск перевірок каталогу."""

import pathlib
import re
import unittest

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[3]
WORKFLOW = ROOT / ".github" / "workflows" / "models.yml"


class ModelsWorkflowTest(unittest.TestCase):
    def setUp(self):
        self.workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
        (self.job,) = self.workflow["jobs"].values()
        self.steps = self.job["steps"]

    def test_runs_on_every_pull_request_and_on_main(self):
        # YAML 1.1 читає ключ on як True; фільтр paths залишив би обов'язковий check в очікуванні
        self.assertEqual(self.workflow[True], {"pull_request": None, "push": {"branches": ["main"]}})

    def test_permissions_are_read_only(self):
        self.assertEqual(self.workflow["permissions"], {"contents": "read"})
        self.assertNotIn("permissions", self.job)

    def test_actions_are_pinned_by_full_sha(self):
        used = [step["uses"] for step in self.steps if "uses" in step]
        self.assertTrue(used)
        for action in used:
            self.assertRegex(action, r"^[\w./-]+@[0-9a-f]{40}$")
        self.assertIs(self.steps[0]["with"]["persist-credentials"], False)

    def test_no_step_can_be_skipped_or_ignored(self):
        for part in (self.job, *self.steps):
            self.assertNotIn("if", part)
            self.assertNotIn("continue-on-error", part)

    def test_runs_license_schema_and_budget_checks(self):
        script = "\n".join(step.get("run", "") for step in self.steps)
        self.assertIn("--require-hashes -r serving/catalog/tests/requirements.txt", script)
        for path in (
            "serving/catalog/tests/catalog_test.py",
            "serving/catalog/tests/gpu_budget_test.py",
            "scripts/checks/gpu-budget.py",
        ):
            with self.subTest(path=path):
                self.assertRegex(script, rf"(?m)^\S*python -B {re.escape(path)}$")

    def test_compares_the_release_with_the_base_and_reports(self):
        script = "\n".join(step.get("run", "") for step in self.steps)
        self.assertIn('git show "$BASE_SHA:tests/release/fixtures/current.json"', script)
        for needle in ("tests/quality/run.py", "scripts/models/compare.py", '>>"$GITHUB_STEP_SUMMARY"', 'exit "$status"'):
            self.assertIn(needle, script)


if __name__ == "__main__":
    unittest.main()
