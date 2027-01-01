#!/usr/bin/env python3
"""Renders platform/gpu/fake-gpu offline and checks the imitated shared card (005 T002)."""

import json
import pathlib
import re
import subprocess
import unittest

import yaml

REPO = pathlib.Path(__file__).resolve().parents[2]
CHART = REPO / "platform" / "gpu" / "fake-gpu"
PINNED = re.compile(r"^ghcr\.io/run-ai/fake-gpu-operator/[a-z-]+:\d+\.\d+\.\d+@sha256:[0-9a-f]{64}$")


def render():
    args = ["helm", "template", "fake-gpu", str(CHART), "--namespace", "fake-gpu"]
    result = subprocess.run(args, capture_output=True, encoding="utf-8", check=False)
    if result.returncode:
        raise AssertionError(result.stderr)
    return [doc for doc in yaml.safe_load_all(result.stdout) if doc]


class FakeGpuTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.docs = render()

    def named(self, kind):
        return {d["metadata"]["name"]: d for d in self.docs if d["kind"] == kind}

    def pods(self):
        workloads = {**self.named("Deployment"), **self.named("DaemonSet")}
        return {name: doc["spec"]["template"]["spec"] for name, doc in workloads.items()}

    def test_only_the_components_that_advertise_a_gpu(self):
        self.assertEqual(sorted(self.pods()), ["device-plugin", "status-updater"])

    def test_images_are_pinned_by_version_and_digest(self):
        for name, pod in self.pods().items():
            for container in pod["containers"]:
                self.assertRegex(container["image"], PINNED, name)
                self.assertIn("limits", container["resources"], name)

    def test_only_the_device_plugin_is_privileged(self):
        for name, pod in self.pods().items():
            for container in pod["containers"]:
                privileged = container.get("securityContext", {}).get("privileged", False)
                self.assertEqual(privileged, name == "device-plugin", name)

    def test_device_plugin_runs_only_on_labelled_nodes(self):
        self.assertEqual(self.pods()["device-plugin"]["nodeSelector"], {"nvidia.com/gpu.deploy.device-plugin": "true"})

    def test_shared_card_is_four_shares_of_96_gib(self):
        topology = yaml.safe_load(self.named("ConfigMap")["topology"]["data"]["topology.yml"])
        self.assertEqual(topology["nodePoolLabelKey"], "run.ai/simulated-gpu-node-pool")
        self.assertEqual(list(topology["nodePools"]), ["shared"])
        pool = topology["nodePools"]["shared"]
        # The fake plugin has no time-slicing, so one share is one imitated device.
        sharing = yaml.safe_load((REPO / "platform/gpu/gpu-operator/values.yaml").read_text())
        config = sharing["gpu-operator"]["devicePlugin"]["config"]["data"]["shared"]
        (resource,) = yaml.safe_load(config)["sharing"]["timeSlicing"]["resources"]
        self.assertEqual(pool["gpuCount"], resource["replicas"])
        self.assertEqual(pool["gpuMemory"], 96 * 1024)

    def test_traffic_is_denied_except_dns_and_the_api_server(self):
        policies = self.named("NetworkPolicy")
        self.assertEqual(sorted(policies), ["default-deny", "dns-and-api"])
        self.assertEqual(policies["default-deny"]["spec"], {"podSelector": {}, "policyTypes": ["Ingress", "Egress"]})
        spec = policies["dns-and-api"]["spec"]
        self.assertEqual(spec["policyTypes"], ["Egress"])
        ports = [port["port"] for rule in spec["egress"] for port in rule["ports"]]
        self.assertEqual(sorted(ports), [53, 53, 6443], json.dumps(spec))

    def test_the_live_job_runs_when_its_cluster_pins_or_command_change(self):
        # The job takes the cluster pins from up.sh and the test command from the Makefile.
        workflow = yaml.safe_load((REPO / ".github/workflows/checks.yml").read_text(encoding="utf-8"))
        (detect,) = [s for s in workflow["jobs"]["fake-gpu"]["steps"] if s.get("id") == "changes"]
        (line,) = [line for line in detect["run"].splitlines() if "git diff --quiet" in line]
        watched = line.split(" -- ")[1].split(" || ")[0].split()
        self.assertLessEqual({"scripts/local/up.sh", "Makefile"}, set(watched))


if __name__ == "__main__":
    unittest.main()
