#!/usr/bin/env python3
"""The admission rules accept the committed canary application and the workflow the release really creates."""

import pathlib
import re
import subprocess
import tempfile
import unittest

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
POLICIES = ROOT / "policies" / "release"
USER = POLICIES / "tests" / "model-rollback-sync" / "user.yaml"


def apply(policy, resource):
    with tempfile.NamedTemporaryFile("w", suffix=".yaml") as file:
        yaml.safe_dump(resource, file)
        file.flush()
        done = subprocess.run(["kyverno", "apply", str(POLICIES / f"{policy}.yaml"), "--resource", file.name, "--userinfo", str(USER)],
                              capture_output=True, encoding="utf-8", check=False)
    return done.returncode, done.stdout + done.stderr


class AdmissionTest(unittest.TestCase):
    def assert_passes(self, policy, resource):
        code, output = apply(policy, resource)
        self.assertEqual(code, 0, output)
        self.assertRegex(output, r"pass: 1, fail: 0")

    def test_committed_canary_application(self):
        app = yaml.safe_load((ROOT / "clusters" / "local" / "apps" / "model-canary.yaml").read_text(encoding="utf-8"))
        self.assert_passes("model-rollback-sync", app)

    def test_workflow_of_the_release(self):
        text = (ROOT / "platform" / "automation" / "model-release" / "workflow.yaml").read_text(encoding="utf-8")
        (template,) = [d for d in yaml.safe_load_all(text) if d["kind"] == "WorkflowTemplate"]
        (tests,) = [t for t in template["spec"]["templates"] if t["name"] == "tests"]
        (repository,) = [p["value"] for p in template["spec"]["arguments"]["parameters"] if p["name"] == "repository"]
        text = tests["resource"]["manifest"].replace("{{workflow.parameters.repository}}", repository)
        manifest = yaml.safe_load(re.sub(r"\{\{[^}]*\}\}", "value", text))
        manifest["metadata"]["name"] = manifest["metadata"].pop("generateName") + "a"
        self.assert_passes("model-release-workflows", manifest)


class ParameterTest(unittest.TestCase):
    def test_parameters_never_become_source_code(self):
        for name in ("workflow.yaml", "premerge.yaml"):
            text = (ROOT / "platform" / "automation" / "model-tests" / name).read_text(encoding="utf-8")
            for source in re.findall(r"(?ms)^ +source: \|\n(.*?)(?=^\S|\Z)", text):
                self.assertNotIn("{{", source, name)


if __name__ == "__main__":
    unittest.main()
