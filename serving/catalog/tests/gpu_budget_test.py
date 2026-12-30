#!/usr/bin/env python3
"""Перевіряє scripts/checks/gpu-budget.py на тимчасовому каталозі."""

import pathlib
import subprocess
import sys
import tempfile
import unittest

import yaml

TESTS = pathlib.Path(__file__).resolve().parent
SCRIPT = TESTS.parents[2] / "scripts" / "checks" / "gpu-budget.py"
CHAT = yaml.safe_load((TESTS / "valid" / "example-chat.yaml").read_text(encoding="utf-8"))


class GpuBudgetTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.catalog = pathlib.Path(directory.name)
        for profile in ("local", "prod"):
            (self.catalog / profile).mkdir()

    def add(self, name, memory, pool="shared", profile="prod", **fields):
        record = {**CHAT, "name": name, "pool": pool, "gpu": {"count": 1, "memoryGiB": memory}, **fields}
        record.pop("fallback")
        text = yaml.safe_dump(record)
        (self.catalog / profile / f"{name}.yaml").write_text(text, encoding="utf-8")

    def run_check(self):
        return subprocess.run(
            [sys.executable, "-B", str(SCRIPT), str(self.catalog)],
            capture_output=True,
            encoding="utf-8",
            check=False,
        )

    def assert_passes(self):
        result = self.run_check()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result.stdout

    def assert_fails(self, message):
        result = self.run_check()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(message, result.stdout)

    def test_empty_catalog_passes_and_reports_the_count(self):
        self.assertIn("записів 0", self.assert_passes())

    def test_sum_equal_to_the_limit_passes(self):
        for name, memory in (("a", 45.1), ("b", 24.9), ("c", 10), ("d", 10)):
            self.add(name, memory)
        self.assert_passes()

    def test_four_models_over_the_limit_on_one_card_fail(self):
        for name, memory in (("a", 70), ("b", 8), ("c", 8), ("d", 8)):
            self.add(name, memory)
        self.assert_fails("prod/shared: 94 ГіБ")

    def test_profiles_are_summed_separately(self):
        self.add("a", 70, profile="prod")
        self.add("a", 70, profile="local")
        self.assert_passes()

    def test_pools_with_whole_cards_are_not_summed(self):
        self.add("a", 80, pool="closed")
        self.add("b", 80, pool="closed")
        self.add("c", 90, pool="deepseek", gpu={"count": 8, "memoryGiB": 90})
        self.assert_passes()

    def test_replicas_do_not_multiply_the_memory(self):
        self.add("a", 70, replicas={"min": 2, "max": 4})
        self.assert_passes()

    def test_record_without_gpu_takes_no_card_memory(self):
        self.add("a", 90)
        record = {**CHAT, "name": "b", "engine": "llamacpp"}
        del record["gpu"], record["fallback"]
        (self.catalog / "prod" / "b.yaml").write_text(yaml.safe_dump(record), encoding="utf-8")
        self.assert_passes()

    def test_nan_memory_fails(self):
        for pool in ("shared", "code"):
            with self.subTest(pool=pool):
                self.add("a", float("nan"), pool=pool)
                self.assert_fails(f"prod/{pool}")

    def test_invalid_record_fails(self):
        for memory in ("70", 91, -1):
            with self.subTest(memory=memory):
                self.add("a", memory)
                self.assert_fails("prod/a:")

    def test_unreadable_catalog_fails(self):
        for name, text in (("a.yaml", "name: a\nname: b\n"), ("a.yaml", "{"), ("a.yml", "{}")):
            with self.subTest(text=text):
                path = self.catalog / "prod" / name
                path.write_text(text, encoding="utf-8")
                self.assert_fails("перевірку не виконано")
                path.unlink()

    def test_missing_profile_directory_has_no_records(self):
        (self.catalog / "local").rmdir()
        self.add("a", 70)
        self.assertIn("записів 1", self.assert_passes())

    def test_missing_catalog_fails(self):
        self.catalog = self.catalog / "none"
        self.assert_fails("перевірку не виконано")


if __name__ == "__main__":
    unittest.main()
