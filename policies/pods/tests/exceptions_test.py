#!/usr/bin/env python3
"""Keeps the pod policy exceptions of the profiles in step with the charts they name (003 T028)."""

import pathlib
import unittest

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[3]


def exceptions(profile):
    path = ROOT / "clusters" / profile / "policies.yaml"
    return [d for d in yaml.safe_load_all(path.read_text(encoding="utf-8")) if d]


def expressions(document):
    return " ".join(c["expression"] for c in document["spec"]["matchConditions"])


class Exceptions(unittest.TestCase):
    def test_only_kyverno_namespace_and_never_images_or_secrets(self):
        for profile in ("local", "ci", "prod"):
            for document in exceptions(profile):
                self.assertEqual(document["kind"], "PolicyException")
                self.assertEqual(document["metadata"]["namespace"], "kyverno")
                self.assertTrue(document["spec"]["matchConditions"])
                for ref in document["spec"]["policyRefs"]:
                    self.assertIn(ref["name"], ("require-non-root", "disallow-privileges", "require-limits"))

    def test_local_and_ci_run_the_same_system_pods(self):
        self.assertEqual(exceptions("local"), exceptions("ci"))
        for document in exceptions("local"):
            self.assertIn(document, exceptions("prod"))

    def test_helper_pod_matches_the_storage_chart(self):
        values = yaml.safe_load((ROOT / "platform/data/storage/local/values.yaml").read_text(encoding="utf-8"))
        helper = next(d for d in exceptions("local") if d["metadata"]["name"] == "local-path-helper")
        self.assertIn(f"'{values['helperImage']}'", expressions(helper))
        self.assertIn(f"'{values['path']}/'", expressions(helper))

    def test_kyverno_reads_exceptions_from_its_own_namespace_only(self):
        values = yaml.safe_load((ROOT / "platform/security/kyverno/values.yaml").read_text(encoding="utf-8"))
        self.assertEqual(values["kyverno"]["features"]["policyExceptions"], {"enabled": True, "namespace": "kyverno"})


if __name__ == "__main__":
    unittest.main()
