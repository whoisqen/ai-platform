"""Перевіряє, що docs/runbooks/local.md називає лише наявні команди й повідомлення."""

import pathlib
import re
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
RUNBOOK = ROOT / "docs/runbooks/local.md"
MAKEFILE = (ROOT / "Makefile").read_text(encoding="utf-8")
SCRIPTS = "".join(p.read_text(encoding="utf-8") for p in sorted((ROOT / "scripts/local").glob("*.sh")))


class RunbookTest(unittest.TestCase):
    def setUp(self):
        self.assertTrue(RUNBOOK.is_file(), "немає docs/runbooks/local.md")
        self.text = RUNBOOK.read_text(encoding="utf-8")

    def test_every_make_target_exists(self):
        targets = re.findall(r"\bmake ([a-z][a-z0-9-]*)", self.text)
        self.assertTrue(targets)
        for target in targets:
            self.assertRegex(MAKEFILE, rf"(?m)^{target}:")

    def test_quoted_messages_exist_in_scripts(self):
        # заголовки третього рівня цитують повідомлення скриптів
        headings = re.findall(r"(?m)^### (.+)$", self.text)
        self.assertTrue(headings)
        for heading in headings:
            messages = re.findall(r"`([^`]+)`", heading)
            self.assertTrue(messages, heading)
            for message in messages:
                self.assertIn(message, SCRIPTS)

    def test_variables_are_read_by_scripts(self):
        for name in re.findall(r"\bAIP_[A-Z_]+", self.text):
            self.assertIn(name, SCRIPTS)

    def test_no_global_docker_cleanup(self):
        self.assertNotIn("system prune", self.text)
        self.assertNotIn("volume prune", self.text)


if __name__ == "__main__":
    unittest.main()
