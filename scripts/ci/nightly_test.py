"""Statically checks .github/workflows/nightly.yml."""

import pathlib
import re
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
PATH = ROOT / ".github/workflows/nightly.yml"
MAKEFILE = (ROOT / "Makefile").read_text(encoding="utf-8")
CHECKS = (ROOT / ".github/workflows/checks.yml").read_text(encoding="utf-8")


class NightlyTest(unittest.TestCase):
    def setUp(self):
        self.assertTrue(PATH.is_file(), ".github/workflows/nightly.yml is missing")
        text = PATH.read_text(encoding="utf-8")
        # comments must not satisfy the checks
        self.text = re.sub(r"(?m)^\s*#.*\n", "", text)

    def test_triggers_are_schedule_and_manual_only(self):
        block = re.search(r"(?m)^on:\n((?:  .*\n)+)", self.text).group(1)
        self.assertEqual(set(re.findall(r"(?m)^  (\w+):", block)), {"schedule", "workflow_dispatch"})
        self.assertRegex(block, r'cron: "\d+ \d+ \* \* \*"')

    def test_permissions_are_read_only(self):
        self.assertIn("\npermissions:\n  contents: read\n", self.text)
        self.assertEqual(self.text.count("permissions:"), 1)
        self.assertNotIn("secrets.", self.text)

    def test_actions_are_pinned_by_sha_as_in_checks(self):
        uses = re.findall(r"uses: (\S+)", self.text)
        self.assertTrue(uses)
        for action in uses:
            self.assertRegex(action, r"@[0-9a-f]{40}$")
            self.assertIn(action, CHECKS)

    def test_mise_is_the_same_as_in_checks_without_cache(self):
        for key in ("version", "sha256"):
            pattern = rf"(?m)^          {key}: (\S+)$"
            self.assertEqual(re.search(pattern, self.text).group(1), re.search(pattern, CHECKS).group(1))
        tools = re.search(r"install_args: (.+)", self.text).group(1).split()
        self.assertLessEqual({"talosctl", "kubectl", "helm"}, set(tools))
        self.assertIn("cache: false", self.text)

    def test_checkout_is_not_shallow(self):
        # make local pushes HEAD to the local Git storage, which rejects a shallow clone
        step = re.search(r"- name: Checkout\n(?:        .*\n)+", self.text).group(0)
        self.assertRegex(step, r"(?m)^          fetch-depth: 0$")

    def test_job_and_first_run_have_timeouts(self):
        self.assertRegex(self.text, r"(?m)^    timeout-minutes: \d+$")
        # SC-001: first run within 30 minutes, repeated within 10
        self.assertRegex(self.text, r"(?m)^        timeout-minutes: 30\n        run: make local$")
        self.assertRegex(self.text, r"(?m)^        timeout-minutes: 10\n        run: make local$")

    def test_repeated_run_has_a_lower_disk_threshold(self):
        # doctor checks the disk for an already running cluster too, with less free space after the first run
        step = re.search(r"- name: Run make local again\n(?:        .*\n)+", self.text).group(0)
        first = int(re.search(r'(?m)^      AIP_MIN_DISK_GB: "(\d+)"', self.text).group(1))
        again = re.search(r'AIP_MIN_DISK_GB: "(\d+)"', step)
        self.assertIsNotNone(again)
        self.assertLess(int(again.group(1)), first)

    def test_runs_local_profile_and_frees_the_subnet_before_cluster_test(self):
        self.assertIn("PROFILE: local\n", self.text)
        order = [self.text.index(f"make {target}\n") for target in ("local", "local-down", "test-cluster")]
        self.assertEqual(order, sorted(order))

    def test_every_make_target_exists(self):
        targets = re.findall(r"\bmake ([a-z0-9-]+)", self.text)
        self.assertTrue(targets)
        for target in targets:
            self.assertRegex(MAKEFILE, rf"(?m)^{target}:")

    def test_cluster_keys_are_not_uploaded(self):
        self.assertNotIn("upload-artifact", self.text)
        self.assertNotRegex(self.text, r"(cat|tail)[^\n]*(kubeconfig|talosconfig)")


if __name__ == "__main__":
    unittest.main()
