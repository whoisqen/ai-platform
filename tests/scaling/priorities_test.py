#!/usr/bin/env python3
"""Checks the order of temporary and regular node groups for the priority expander (006 T019, US3.3)."""

import pathlib
import re
import sys
import unittest

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
CONFIG = ROOT / "platform" / "gpu" / "cluster-autoscaler" / "priorities.yaml"
SCHEDULE = ROOT / "serving" / "schedule.yaml"


class PrioritiesTest(unittest.TestCase):
    def setUp(self):
        self.manifest = yaml.safe_load(CONFIG.read_text(encoding="utf-8"))
        self.priorities = yaml.safe_load(self.manifest["data"]["priorities"])
        self.pools = sorted(yaml.safe_load(SCHEDULE.read_text(encoding="utf-8"))["schedule"]["pools"])

    def chosen(self, groups):
        """Returns the groups of the highest priority that has a match, as the expander does."""
        for priority in sorted(self.priorities, reverse=True):
            found = [g for g in groups if any(re.search(p, g) for p in self.priorities[priority])]
            if found:
                return found
        return []

    def test_name_and_key_read_by_the_autoscaler(self):
        self.assertEqual(self.manifest["kind"], "ConfigMap")
        self.assertEqual(self.manifest["metadata"]["name"], "cluster-autoscaler-priority-expander")
        self.assertEqual(list(self.manifest["data"]), ["priorities"])

    def test_temporary_servers_are_chosen_first(self):
        for pool in self.pools:
            with self.subTest(pool=pool):
                self.assertEqual(self.chosen([pool, f"{pool}-preemptible"]), [f"{pool}-preemptible"])

    def test_regular_server_is_chosen_without_temporary_ones(self):
        for pool in self.pools:
            with self.subTest(pool=pool):
                self.assertEqual(self.chosen([pool]), [pool])

    def test_suffix_must_end_the_name(self):
        temporary = self.priorities[max(self.priorities)]
        self.assertFalse(any(re.search(p, "preemptible-pool") for p in temporary))
        self.assertFalse(any(re.search(p, "code-preemptible-old") for p in temporary))


if __name__ == "__main__":
    sys.exit(unittest.main())
