#!/usr/bin/env python3
"""Applies the policies to every workload prod renders and to the GPU operands (003 T028; needs helm, kyverno, network)."""

import copy
import os
import pathlib
import re
import subprocess
import sys
import tempfile
import unittest

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "scripts" / "ci"))
import manifests  # noqa: E402

POLICIES = ROOT / "policies"
EXCEPTIONS = POLICIES / "exceptions" / "prod"
POD_POLICIES = ("require-non-root", "disallow-privileges", "require-limits")
# Argo CD directory sources apply the top level only, so this is what each Application installs.
SOURCES = {
    "pods": {"disallow-privileges", "require-limits", "require-non-root"},
    "images": {"own-images", "public-images"},
    "secrets": {"secrets-in-configmaps", "secrets-in-env"},
    "release": {"model-release-workflows", "model-rollback-sync"},
    "gateway": {"restrict-envoyproxy", "restrict-lua"},
}
APPLIED = [*sorted((POLICIES / "pods").glob("*.yaml")), *sorted((POLICIES / "secrets").glob("*.yaml")),
           POLICIES / "images" / "public-images.yaml"]
CHECKED = {"Pod", "Deployment", "StatefulSet", "DaemonSet", "Job", "CronJob", "ConfigMap"}


def documents(path):
    return [d for d in yaml.safe_load_all(path.read_text(encoding="utf-8")) if d]


def render_prod(kinds=CHECKED):
    """Every object of the given kinds of the prod Applications and of Argo CD, with its namespace."""
    (ROOT / ".local").mkdir(exist_ok=True)
    for name in ("cache", "config", "data"):
        os.environ[f"HELM_{name.upper()}_HOME"] = str(ROOT / ".local" / "manifests-cache" / "helm" / name)
    found = []
    with tempfile.TemporaryDirectory(prefix="prod-render-", dir=ROOT / ".local") as work:
        applications = [d for f in sorted((ROOT / "clusters" / "prod" / "apps").glob("*.yaml")) for d in documents(f)]
        # Argo CD is installed by hand, not by an Application, and the same admission applies to it.
        applications.append({"metadata": {"name": "argocd"}, "spec": {
            "destination": {"namespace": "argocd"},
            "source": {"path": "platform/delivery/argocd", "helm": {"valueFiles": ["values.yaml", "values-prod.yaml"]}}}})
        for application in applications:
            checker = manifests.Checker(ROOT, pathlib.Path(work) / application["metadata"]["name"])
            checker.work.mkdir()
            for top in manifests.COPIED:
                manifests.shutil.copytree(ROOT / top, checker.work / "repo" / top, symlinks=True)
            checker.check_application(application, application["metadata"]["name"], "prod")
            if checker.failures:
                raise AssertionError(checker.failures)
            for text in checker.documents:
                for document in yaml.safe_load_all(text):
                    if not document or document.get("kind") not in kinds:
                        continue
                    # Argo CD does not run Helm test hooks.
                    if document["metadata"].get("annotations", {}).get("helm.sh/hook") == "test":
                        continue
                    document["metadata"].setdefault("namespace", application["spec"]["destination"]["namespace"])
                    found.append(document)
    return found


def apply(resources, exceptions=True, without=()):
    """Returns (pass, fail, error, output); kyverno rejects two objects of one name in one run."""
    batches = []
    for resource in resources:
        key = (resource["kind"], resource["metadata"]["name"])
        batch = next((b for b in batches if key not in b), None)
        if batch is None:
            batches.append(batch := {})
        batch[key] = resource
    totals, output = [0, 0, 0], ""
    with tempfile.TemporaryDirectory() as work:
        merged = pathlib.Path(work, "exceptions.yaml")
        files = [ROOT / "clusters" / "prod" / "policies.yaml", *sorted(EXCEPTIONS.glob("*.yaml"))]
        merged.write_text(yaml.safe_dump_all(
            d for p in files for d in documents(p) if d["metadata"]["name"] not in without), encoding="utf-8")
        for batch in batches:
            path = pathlib.Path(work, "resources.yaml")
            path.write_text(yaml.safe_dump_all(batch.values()), encoding="utf-8")
            args = ["kyverno", "apply", *map(str, APPLIED), "--resource", str(path)]
            if exceptions:
                args += ["--exceptions", str(merged)]
            result = subprocess.run(args, capture_output=True, encoding="utf-8", check=False)
            summary = re.search(r"pass: (\d+), fail: (\d+), warn: \d+, error: (\d+)", result.stdout)
            if not summary:
                raise AssertionError(result.stdout + result.stderr)
            totals = [a + int(b) for a, b in zip(totals, summary.groups())]
            output += result.stdout if int(summary[2]) or int(summary[3]) else ""
    return (*totals, output)


def operands():
    """The operand pods with the images and resources of the chart values."""
    values = yaml.safe_load(
        (ROOT / "platform/gpu/gpu-operator/values.yaml").read_text(encoding="utf-8"))["gpu-operator"]
    repositories = {"validator": "nvcr.io/nvidia/gpu-operator", "devicePlugin": "nvcr.io/nvidia/k8s-device-plugin",
                    "gfd": "nvcr.io/nvidia/k8s-device-plugin", "dcgmExporter": "nvcr.io/nvidia/k8s/dcgm-exporter"}
    result = []
    for document in documents(POLICIES / "exceptions" / "tests" / "gpu-operands.yaml"):
        spec = document["spec"]["template"]["spec"] if document["kind"] == "DaemonSet" else document["spec"]
        owner = {"nvidia-device-plugin": "devicePlugin", "nvidia-gpu-feature-discovery": "gfd",
                 "nvidia-dcgm-exporter": "dcgmExporter"}.get(spec["serviceAccountName"], "validator")
        for field in ("initContainers", "containers"):
            for container in spec.get(field, []):
                component = container["image"]
                container["image"] = f"{repositories[component]}:{values[component]['version']}"
                # The operator gives validation containers the validator resources and the rest their own.
                source = "validator" if component == "validator" else owner
                if document["kind"] != "Pod" and "resources" in values[source]:
                    container["resources"] = values[source]["resources"]
        result.append(document)
        if document["kind"] == "DaemonSet":
            template = copy.deepcopy(document["spec"]["template"])
            template["metadata"].update(name=document["metadata"]["name"] + "-abcde", namespace="gpu-operator")
            result.append({"apiVersion": "v1", "kind": "Pod", **template})
    return result


class Sources(unittest.TestCase):
    def test_each_directory_holds_exactly_its_policies(self):
        for directory, names in SOURCES.items():
            found = {d["metadata"]["name"] for f in (POLICIES / directory).glob("*.yaml") for d in documents(f)}
            self.assertEqual(found, names, directory)

    def test_prod_exceptions_cover_pod_policies_only(self):
        found = [d for f in sorted(EXCEPTIONS.glob("*.yaml")) for d in documents(f)]
        self.assertTrue(found)
        for document in found:
            self.assertEqual((document["kind"], document["metadata"]["namespace"]), ("PolicyException", "kyverno"))
            self.assertTrue(document["spec"]["matchConditions"])
            for reference in document["spec"]["policyRefs"]:
                self.assertIn(reference["name"], POD_POLICIES)


class Admission(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rendered = render_prod()

    def test_every_prod_render_is_admitted(self):
        passed, failed, errors, output = apply(self.rendered)
        self.assertGreater(passed, 100)
        self.assertEqual((failed, errors), (0, 0), output)

    def test_gpu_operands_are_admitted(self):
        passed, failed, errors, output = apply(operands())
        self.assertGreater(passed, 0)
        self.assertEqual((failed, errors), (0, 0), output)

    def test_an_exception_does_not_cover_another_image_or_account(self):
        pods = [d for d in operands() if d["kind"] == "Pod"]
        for change in ("image", "account"):
            forged = copy.deepcopy(pods)
            for pod in forged:
                if change == "account":
                    pod["spec"]["serviceAccountName"] = "default"
                else:
                    for container in pod["spec"]["containers"]:
                        container["image"] = "docker.io/library/busybox@sha256:" + "0" * 64
            for pod in forged:
                self.assertGreater(apply([pod])[1], 0, f"{change}: {pod['metadata']['name']}")

    def test_host_paths_stay_bounded(self):
        # The older, wider CSI exception of the profile is left out: it would hide the bound of the new one.
        checked = set()
        for document in self.rendered:
            name = document["metadata"]["name"]
            if name not in ("gpu-operator-node-feature-discovery-worker", "csi-mounted-fs-path-plugin"):
                continue
            template = copy.deepcopy(document["spec"]["template"])
            template["metadata"].update(name=name + "-abcde", namespace=document["metadata"]["namespace"])
            pod = {"apiVersion": "v1", "kind": "Pod", **template}
            self.assertEqual(apply([pod], without=("csi-mounted-fs-path",))[1:3], (0, 0), name)
            pod["spec"]["volumes"].append({"name": "extra", "hostPath": {"path": "/root"}})
            self.assertGreater(apply([pod], without=("csi-mounted-fs-path",))[1], 0, name)
            checked.add(name)
        self.assertEqual(len(checked), 2)


if __name__ == "__main__":
    unittest.main()
