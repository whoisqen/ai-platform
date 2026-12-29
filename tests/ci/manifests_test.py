#!/usr/bin/env python3
"""Runs the manifest checker on bad samples; needs helm, kubeconform, kyverno and the network."""

import pathlib
import subprocess
import sys
import unittest

TESTS = pathlib.Path(__file__).resolve().parent
CHECKER = TESTS.parents[1] / "scripts" / "ci" / "manifests.py"
FIXTURES = TESTS / "fixtures"


def run(*args):
    result = subprocess.run(
        [sys.executable, "-B", str(CHECKER), *map(str, args)], capture_output=True, encoding="utf-8", check=False
    )
    return result.returncode, result.stdout + result.stderr


class FileTest(unittest.TestCase):
    def rejected(self, name, *expected):
        code, output = run("--file", FIXTURES / "manifests" / name)
        self.assertEqual(code, 1, output)
        lines = [line for line in output.splitlines() if line.startswith("FAIL") and name in line]
        for text in expected:
            self.assertTrue(any(text in line for line in lines), output)

    def test_valid_manifest_passes(self):
        code, output = run("--file", FIXTURES / "manifests" / "valid.yaml")
        self.assertEqual(code, 0, output)

    def test_wrong_type(self):
        self.rejected("wrong-type.yaml", "schema", "replicas")

    def test_unknown_field(self):
        self.rejected("unknown-field.yaml", "schema", "replicaCount")

    def test_missing_field(self):
        self.rejected("missing-field.yaml", "schema", "selector")

    def test_custom_resource(self):
        self.rejected("bad-application.yaml", "schema", "project")

    def test_kind_without_schema_is_not_skipped(self):
        self.rejected("unknown-kind.yaml", "schema", "Unheard")

    def test_image_without_digest(self):
        self.rejected("tag-only-image.yaml", "policy public-images")

    def test_local_registry_outside_the_local_profile(self):
        self.rejected("local-registry-image.yaml", "policy public-images")


class RepositoryTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.code, cls.output = run("--root", FIXTURES / "repo")

    def failures(self, *expected):
        self.assertEqual(self.code, 1, self.output)
        lines = [line for line in self.output.splitlines() if line.startswith("FAIL")]
        self.assertTrue(any(all(text in line for text in expected) for line in lines), self.output)

    def test_profile_values_are_rendered_and_reported(self):
        self.failures("platform/demo/broken/templates/deployment.yaml", "[prod]", "replicas")

    def test_application_with_a_missing_path(self):
        self.failures("clusters/local/apps/missing.yaml", "platform/demo/absent")

    def lines(self, chart):
        return [line for line in self.output.splitlines() if line.startswith(f"FAIL platform/demo/{chart}/")]

    def test_shared_values_are_used_where_no_application_exists(self):
        self.assertIn("Rendered platform/demo/routed: local,local-lite,ci,prod", self.output)

    def test_local_registry_is_accepted_in_local_and_rejected_in_prod(self):
        self.assertNotIn("FAIL platform/demo/routed [", self.output)
        lines = self.lines("routed")
        self.assertEqual(len(lines), 1, self.output)
        self.assertIn("[prod]: policy public-images", lines[0])

    def test_defaults_are_checked_where_no_application_overrides_them(self):
        lines = self.lines("leaky")
        self.assertEqual(len(lines), 1, self.output)
        self.assertIn("[local-lite,ci,prod]: policy public-images", lines[0])


if __name__ == "__main__":
    unittest.main()
