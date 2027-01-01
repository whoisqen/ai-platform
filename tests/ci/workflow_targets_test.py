#!/usr/bin/env python3
"""Checks that CI runs every network test of the Makefile and that no test target is defined twice."""

import pathlib
import re
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]


class WorkflowTargets(unittest.TestCase):
    def test_network_tests_run_in_a_workflow(self):
        makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
        targets = re.search(r"(?m)^NETWORK_TESTS := (.+)$", makefile).group(1).split()
        workflows = "".join(
            re.sub(r"(?m)^\s*#.*\n", "", path.read_text(encoding="utf-8"))
            for path in (ROOT / ".github" / "workflows").glob("*.yml")
        )
        missing = [t for t in targets if not re.search(rf"\bmake {t}(?![\w-])", workflows)]
        self.assertEqual(missing, [])

    # Make keeps only the last recipe of a target, so a second definition silently drops tests.
    def test_every_target_is_defined_once(self):
        makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
        names = re.findall(r"(?m)^(test-[a-z0-9-]+):(?! export )", makefile)
        self.assertEqual(sorted({n for n in names if names.count(n) > 1}), [])


if __name__ == "__main__":
    unittest.main()
