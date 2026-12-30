"""Checks that docs/runbooks/disaster-recovery.md names only what exists in the repository (009 T008)."""

import pathlib
import re
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
RUNBOOK = ROOT / "docs/runbooks/disaster-recovery.md"
TOP = "apps|clusters|docs|infra|observability|platform|policies|scripts|serving|talos|tests"


def read(path):
    return (ROOT / path).read_text(encoding="utf-8")


class DisasterRunbookTest(unittest.TestCase):
    def setUp(self):
        self.assertTrue(RUNBOOK.is_file(), "docs/runbooks/disaster-recovery.md is missing")
        self.text = RUNBOOK.read_text(encoding="utf-8")

    def section(self, title):
        match = re.search(rf"(?ms)^## {re.escape(title)}$(.*?)(?=^## |\Z)", self.text)
        self.assertIsNotNone(match, f"no section '{title}'")
        return match.group(1)

    def test_has_both_procedures_and_their_limits(self):
        for title in ("Before you start", "Recover in the same location", "Relocate to another location",
                      "Verify", "Not verified"):
            self.assertTrue(self.section(title).strip(), title)

    def test_links_and_paths_exist(self):
        links = re.findall(r"\]\((?!https?:|#)([^)#]+)", self.text)
        self.assertTrue(links)
        for link in links:
            self.assertTrue((RUNBOOK.parent / link).exists(), link)
        for path in re.findall(rf"(?<![\w./-])(?:\./)?((?:{TOP})/[\w./-]*[\w/])", re.sub(r"\]\([^)]*\)", "]", self.text)):
            self.assertTrue((ROOT / path).exists(), path)

    def test_make_targets_exist(self):
        for target in re.findall(r"\bmake ([a-z][a-z0-9-]*)", self.text):
            self.assertRegex(read("Makefile"), rf"(?m)^{target}:")

    def test_relocation_variables_exist(self):
        names = re.findall(r"(?m)^\| `([a-z_]+)` \|", self.section("Relocate to another location"))
        self.assertGreaterEqual(set(names), {"name", "region", "backup_region", "gpu_platform", "gpu_preset"})
        declared = re.findall(r'(?m)^variable "(\w+)"', read("infra/envs/prod/cluster/variables.tf"))
        self.assertLessEqual(set(names), set(declared))

    def test_h200_card_memory_matches_the_catalog(self):
        value = re.search(r"gpu-h200-sxm:\s*\n\s*cardMemoryGiB: (\d+)", read("serving/catalog/gpu-types.yaml")).group(1)
        self.assertIn(f"cardMemoryGiB: {value}", self.section("Relocate to another location"))

    def test_failed_openbao_restore_removes_the_temporary_access(self):
        section = self.section("Recover in the same location")
        self.assertIn("bao delete auth/kubernetes/role/openbao-restore", section)
        self.assertIn("bao policy delete openbao-restore", section)

    def test_every_database_with_dumps_has_a_restore_step(self):
        # US2.3: chat history is in MongoDB, so its copies must be listed and restored
        self.assertTrue((ROOT / "platform/data/backup/templates/mongodb.yaml").is_file())
        self.assertIn("`6h/mongodb/`", self.section("What is recovered"))
        self.assertIn("mongorestore", self.section("Recover in the same location"))

    def test_the_defined_database_clusters_are_named(self):
        name = re.search(r"(?m)^database:\n(?:  .*\n)*?  name: ([\w-]+)", read("platform/security/keycloak/values.yaml")).group(1)
        self.assertIn(f"`{name}`", self.section("Recover in the same location"))
        self.assertNotIn("No database `Cluster` is defined", self.text)

    def test_backup_prefixes_match_retention(self):
        prefixes = re.findall(r'(?m)^\s+"([a-z0-9]+/)"\s+= \d+', read("infra/modules/storage/retention.tf"))
        self.assertTrue(prefixes)
        for prefix in prefixes:
            self.assertIn(f"`{prefix}", self.text)


if __name__ == "__main__":
    unittest.main()
