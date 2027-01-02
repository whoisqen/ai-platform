#!/usr/bin/env python3
"""Runs the private values check on small made-up repositories."""

import pathlib
import sys
import tempfile
import unittest

import yaml

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import private_values

APP = "clusters/prod/apps/web.yaml"
EXAMPLE = "clusters/prod/private-example/web.yaml"
OVERLAY = "$private/clusters/prod/web.yaml"
CHART = "platform/demo/web"


def application(repository="https://git.example.invalid/config.git", **helm):
    helm.setdefault("valueFiles", ["values.yaml", "values-prod.yaml", OVERLAY])
    return {
        "spec": {
            "sources": [
                {"path": CHART, "targetRevision": "main", "helm": helm},
                {"repoURL": repository, "targetRevision": "main", "ref": "private"},
            ]
        }
    }


class PrivateValuesTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="private-values-")
        self.addCleanup(temporary.cleanup)
        self.root = pathlib.Path(temporary.name)
        self.write(APP, application())
        self.write(f"{CHART}/Chart.yaml", {"name": "web"})
        self.write(f"{CHART}/values.yaml", {"host": ""})
        self.write(f"{CHART}/values-prod.yaml", {"host": "https://web.example.test"})
        self.write(EXAMPLE, {"host": "https://web.corp.example.com"})

    def write(self, name, content):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content if isinstance(content, str) else yaml.safe_dump(content), encoding="utf-8")

    def assert_passes(self):
        self.assertEqual(private_values.check(self.root), [])

    def assert_fails(self, *words):
        failures = private_values.check(self.root)
        self.assertTrue(any(all(word in line for word in words) for line in failures), failures)

    def test_an_overlaid_placeholder_passes(self):
        self.assert_passes()

    def test_a_placeholder_without_an_example(self):
        (self.root / EXAMPLE).unlink()
        self.assert_fails("host", "has no entry")

    def test_a_documentation_network_is_a_placeholder(self):
        self.write(f"{CHART}/values-prod.yaml", {"host": "https://web.example.test", "cidrs": ["192.0.2.10/32"]})
        self.assert_fails("cidrs", "has no entry")

    def test_the_example_differs_from_the_placeholder(self):
        self.write(EXAMPLE, {"host": "https://web.example.test"})
        self.assert_fails("different fake value")

    def test_the_example_holds_no_real_address(self):
        self.write(EXAMPLE, {"host": "https://web.corp.io"})
        self.assert_fails("web.corp.io", "not a fake address")

    def test_the_application_references_the_file(self):
        self.write(APP, application(valueFiles=["values.yaml", "values-prod.yaml"]))
        self.assert_fails("does not reference")

    def test_inline_values_would_win(self):
        self.write(APP, application(valuesObject={"host": "https://web.example.test"}))
        self.assert_fails("host", "win over the overlay")

    def test_parameters_would_win(self):
        self.write(APP, application(parameters=[{"name": "host", "value": "x"}]))
        self.assert_fails("host", "win over the overlay")

    def test_a_later_value_file_would_win(self):
        self.write(APP, application(valueFiles=["values.yaml", OVERLAY, "values-prod.yaml"]))
        self.assert_fails("after the overlay")

    def test_missing_files_are_not_ignored(self):
        self.write(APP, application(ignoreMissingValueFiles=True))
        self.assert_fails("ignoreMissingValueFiles")

    def test_an_example_without_an_application(self):
        self.write("clusters/prod/private-example/gone.yaml", {"host": "https://gone.example.com"})
        self.assert_fails("gone.yaml", "stale")

    def test_an_example_key_without_a_placeholder(self):
        self.write(EXAMPLE, {"host": "https://web.corp.example.com", "old": 1})
        self.assert_fails("old", "stale")

    def test_one_repository_address(self):
        self.write("clusters/prod/apps/api.yaml", application("https://other.example.invalid/c.git", valueFiles=[]))
        self.assert_fails("one repository address")

    def test_a_replaced_repository_address_passes(self):
        self.write(APP, application("https://github.com/someone/config.git"))
        self.assert_passes()

    def test_a_placeholder_in_a_template(self):
        self.write(f"{CHART}/templates/a.yaml", "url: https://api.example.test/x\n")
        self.assert_fails("templates/a.yaml", "not overlaid")

    def test_a_file_repeating_an_overlaid_value_passes(self):
        self.write(f"{CHART}/auth.yaml", "issuer: https://web.example.test\n")
        self.assert_passes()

    def test_comments_readmes_tests_and_other_profiles_are_ignored(self):
        self.write(f"{CHART}/templates/a.yaml", "a: 1  # https://api.example.test\n{{ .Values.test }}\n")
        self.write(f"{CHART}/README.md", "https://api.example.test\n")
        self.write(f"{CHART}/tests/a.yaml", "url: https://api.example.test\n")
        self.write(f"{CHART}/values-local.yaml", {"url": "https://api.example.test"})
        self.assert_passes()

    def test_a_chart_installed_by_hand(self):
        self.write("platform/delivery/argocd/values-prod.yaml", {"url": "https://argocd.example.test"})
        self.write("platform/delivery/argocd/values.yaml", {})
        self.assert_fails("argocd", "url", "has no entry")


if __name__ == "__main__":
    unittest.main()
