#!/usr/bin/env python3
"""Runs the manifest checker on bad samples; needs helm, kubeconform, kyverno and the network."""

import importlib.util
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest

TESTS = pathlib.Path(__file__).resolve().parent
REPO = TESTS.parents[1]
CHECKER = REPO / "scripts" / "ci" / "manifests.py"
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

OPENBAO = "platform/security/openbao"
NO_SEAL = "seal.config is required"
NO_TLS = "tls.enabled is required"
PROD_APPLICATION = f"""apiVersion: argoproj.io/v1alpha1
kind: Application
metadata:
  name: openbao
  namespace: argocd
spec:
  project: default
  destination:
    server: https://kubernetes.default.svc
    namespace: openbao
  source:
    repoURL: https://example.org/repo.git
    path: {OPENBAO}
    helm:
      valueFiles: [values-prod.yaml]
"""


class OpenBaoTest(unittest.TestCase):
    """Checks a copy of the real chart, so each case can break it."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="openbao-")
        self.addCleanup(temporary.cleanup)
        self.root = pathlib.Path(temporary.name)
        shutil.copytree(REPO / OPENBAO, self.root / OPENBAO, ignore=shutil.ignore_patterns("charts"))

    def edit(self, name, old, new):
        path = self.root / OPENBAO / name
        text = path.read_text(encoding="utf-8")
        self.assertIn(old, text)
        path.write_text(text.replace(old, new), encoding="utf-8")

    def check(self):
        return run("--root", self.root)

    def failed(self, output, profile, reason):
        lines = [line for line in output.splitlines() if line.startswith("FAIL") and f"[{profile}]" in line]
        return any(reason in line for line in lines)

    def test_every_profile_is_rendered(self):
        code, output = self.check()
        self.assertEqual(code, 0, output)
        self.assertIn(f"Rendered {OPENBAO}: local,local-lite,ci,prod", output)
        self.assertIn(f"Check-only values, not deployable: {OPENBAO} [prod]", output)

    def test_tls_choice_is_still_required(self):
        self.edit("values-local.yaml", "tls:\n  enabled: false\n", "")
        self.edit("values-prod.yaml", "tls:\n  enabled: true\n", "")
        code, output = self.check()
        self.assertEqual(code, 1, output)
        for profile in ("local", "local-lite", "ci", "prod"):
            self.assertTrue(self.failed(output, profile, NO_TLS), output)

    def test_application_gets_no_check_only_values(self):
        apps = self.root / "clusters" / "prod" / "apps"
        apps.mkdir(parents=True)
        (apps / "openbao.yaml").write_text(PROD_APPLICATION, encoding="utf-8")
        code, output = self.check()
        self.assertEqual(code, 1, output)
        self.assertTrue(self.failed(output, "prod", NO_SEAL), output)
        self.assertNotIn("Check-only values", output)

    def test_profile_values_override_check_only_values(self):
        self.edit("values-prod.yaml", "tls:\n", 'seal:\n  config: ""\ntls:\n')
        code, output = self.check()
        self.assertEqual(code, 1, output)
        self.assertTrue(self.failed(output, "prod", NO_SEAL), output)


class CheckOnlyValuesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location("manifests", CHECKER)
        cls.checker = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.checker)

    def test_lists_are_explicit(self):
        self.assertEqual(self.checker.FOLLOWS_LOCAL, {OPENBAO: ("local-lite", "ci")})
        self.assertEqual(self.checker.CHECK_ONLY, {(OPENBAO, "prod"): 'seal:\n  config: seal "check-only" {}\n'})

    def test_placeholder_is_still_needed_and_never_deployed(self):
        # Once 003/T007 sets the prod seal, the CHECK_ONLY entry has to be removed.
        self.assertNotIn("seal:", (REPO / OPENBAO / "values-prod.yaml").read_text(encoding="utf-8"))
        for top in ("platform", "apps", "serving", "clusters"):
            for path in (REPO / top).glob("**/*.y*ml"):
                self.assertNotIn('"check-only"', path.read_text(encoding="utf-8"), path)


if __name__ == "__main__":
    unittest.main()
