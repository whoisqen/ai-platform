#!/usr/bin/env python3
"""The admission rules accept the committed canary application and the workflow the release really creates."""

import copy
import json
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


class UpdateTest(unittest.TestCase):
    """The kyverno CLI cannot set oldObject, so a copy of the policy reads the old object from a variable."""

    def setUp(self):
        app = yaml.safe_load((ROOT / "clusters" / "local" / "apps" / "model-canary.yaml").read_text(encoding="utf-8"))
        app["metadata"]["labels"] = {"app.kubernetes.io/instance": "root"}
        app["metadata"]["annotations"] |= {"argocd.argoproj.io/tracking-id": "root:model-canary",
                                           "kubectl.kubernetes.io/last-applied-configuration": "{}"}
        app["status"] = {"sync": {"status": "Synced"}, "history": [{"id": 1}]}
        app["operation"] = {"sync": {"revision": "abc"}}
        self.old = app

    def update(self, change, old=None):
        old = old or self.old
        new = copy.deepcopy(old)
        change(new)
        text = (POLICIES / "model-rollback-sync.yaml").read_text(encoding="utf-8")
        policy = yaml.safe_load(text.replace("oldObject", "variables.old"))
        policy["spec"]["variables"][:0] = [{"name": "old", "expression": f"json.unmarshal({json.dumps(json.dumps(old))})"}]
        with tempfile.TemporaryDirectory() as directory:
            paths = [pathlib.Path(directory) / name for name in ("policy.yaml", "resource.yaml")]
            for path, data in zip(paths, (policy, new)):
                path.write_text(yaml.safe_dump(data), encoding="utf-8")
            done = subprocess.run(["kyverno", "apply", str(paths[0]), "--resource", str(paths[1]), "--userinfo", str(USER)],
                                  capture_output=True, encoding="utf-8", check=False)
        return done.stdout + done.stderr

    def test_the_patches_of_the_rollback_pass(self):
        meta = lambda app: app["metadata"]["annotations"]
        changes = {
            "nothing": lambda app: None,
            "sync off": lambda app: app["spec"]["syncPolicy"].pop("automated"),
            "refresh added": lambda app: meta(app).update({"argocd.argoproj.io/refresh": "hard"}),
        }
        for name, change in changes.items():
            with self.subTest(name):
                self.assertRegex(self.update(change), r"pass: 1, fail: 0, warn: 0, error: 0")
        idle = copy.deepcopy(self.old)
        del idle["operation"]
        self.assertRegex(self.update(lambda app: app["spec"]["syncPolicy"].pop("automated"), idle), r"pass: 1, fail: 0, warn: 0, error: 0")

    def test_other_changes_are_refused(self):
        notes = lambda app: app["metadata"]["annotations"]
        changes = {
            "status removed": lambda app: app.pop("status"),
            "status null": lambda app: app.update(status=None),
            "status changed": lambda app: app["status"].update(history=[]),
            "operation removed": lambda app: app.pop("operation"),
            "operation null": lambda app: app.update(operation=None),
            "operation changed": lambda app: app["operation"].update(sync={"revision": "def"}),
            "label changed": lambda app: app["metadata"]["labels"].update({"app.kubernetes.io/instance": "other"}),
            "label removed": lambda app: app["metadata"].pop("labels"),
            "sync wave changed": lambda app: notes(app).update({"argocd.argoproj.io/sync-wave": "0"}),
            "tracking id removed": lambda app: notes(app).pop("argocd.argoproj.io/tracking-id"),
            "last applied changed": lambda app: notes(app).update({"kubectl.kubernetes.io/last-applied-configuration": "x"}),
            "annotations removed": lambda app: app["metadata"].pop("annotations"),
            "annotation added": lambda app: notes(app).update({"other": "x"}),
        }
        for name, change in changes.items():
            with self.subTest(name):
                self.assertRegex(self.update(change), r"pass: 0, fail: 1, warn: 0, error: 0")

    def test_empty_fields_cannot_be_added(self):
        bare = copy.deepcopy(self.old)
        del bare["operation"], bare["status"]
        self.assertRegex(self.update(lambda app: app["spec"]["syncPolicy"].pop("automated"), bare), r"pass: 1, fail: 0, warn: 0, error: 0")
        for field in ("operation", "status"):
            with self.subTest(field):
                self.assertRegex(self.update(lambda app: app.update({field: {}}), bare), r"pass: 0, fail: 1, warn: 0, error: 0")


class ParameterTest(unittest.TestCase):
    def test_parameters_never_become_source_code(self):
        for name in ("workflow.yaml", "premerge.yaml"):
            text = (ROOT / "platform" / "automation" / "model-tests" / name).read_text(encoding="utf-8")
            for source in re.findall(r"(?ms)^ +source: \|\n(.*?)(?=^\S|\Z)", text):
                self.assertNotIn("{{", source, name)


if __name__ == "__main__":
    unittest.main()
