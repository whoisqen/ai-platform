#!/usr/bin/env python3
"""Prod exposure and identity: storage network policy and gateway address (offline, no cluster)."""

import hashlib
import pathlib
import re
import shutil
import subprocess
import tempfile
import unittest

import yaml

REPO = pathlib.Path(__file__).resolve().parents[2]
CACHE = REPO / ".local" / "charts"
KUBE = "1.37.4"
# archive -> (helm pull arguments, sha256)
ARCHIVES = {
    "cilium-1.20.6.tgz": (
        ["cilium", "--repo", "https://helm.cilium.io/", "--version", "1.20.6"],
        "f7039072dc5b78e038aa6327deb37f6e74f9a0a659b9a2113e9616aab750d46a",
    ),
    "csi-mounted-fs-path-0.1.10.tgz": (
        ["oci://cr.eu-north1.nebius.cloud/mk8s/helm/csi-mounted-fs-path", "--version", "0.1.10"],
        "45029f21afbba042ff8a3e8c243775b76d9865043254154081487e65b24bdd8c",
    ),
}


def archive(name):
    arguments, sha256 = ARCHIVES[name]
    path = CACHE / name
    if not path.is_file():
        CACHE.mkdir(parents=True, exist_ok=True)
        subprocess.run(["helm", "pull", *arguments, "--destination", str(CACHE)], check=True, capture_output=True)
    if hashlib.sha256(path.read_bytes()).hexdigest() != sha256:
        raise AssertionError(f"{name}: unexpected content")
    return path


def render(chart, release, namespace, values=("values.yaml",), archives=(), extra=()):
    with tempfile.TemporaryDirectory() as work:
        copy = pathlib.Path(work) / chart
        shutil.copytree(REPO / chart, copy, ignore=shutil.ignore_patterns("charts"))
        # charts reach dashboards through relative symlinks
        shutil.copytree(REPO / "observability", pathlib.Path(work) / "observability")
        (copy / "charts").mkdir()
        for name in archives:
            shutil.copy(archive(name), copy / "charts")
        args = ["helm", "template", release, str(copy), "--namespace", namespace, "--kube-version", KUBE]
        for name in values:
            args += ["-f", str(copy / name)]
        result = subprocess.run([*args, *extra], capture_output=True, text=True, check=False)
    if result.returncode:
        raise AssertionError(result.stderr)
    return [doc for doc in yaml.safe_load_all(result.stdout) if doc]


def of_kind(docs, kind):
    return {doc["metadata"]["name"]: doc for doc in docs if doc["kind"] == kind}


class StorageTest(unittest.TestCase):
    def test_render_contains_the_policy_of_the_driver(self):
        docs = render(
            "platform/data/storage/prod", "storage", "storage", archives=["csi-mounted-fs-path-0.1.10.tgz"]
        )
        policy = of_kind(docs, "CiliumNetworkPolicy")["csi-mounted-fs-path"]
        self.assertEqual(policy["metadata"]["namespace"], "storage")
        selector = policy["spec"]["endpointSelector"]["matchLabels"]
        workloads = [d for d in docs if d["kind"] in ("DaemonSet", "Deployment", "StatefulSet")]
        self.assertTrue(workloads)
        for workload in workloads:
            labels = workload["spec"]["template"]["metadata"]["labels"]
            self.assertLessEqual(selector.items(), labels.items(), workload["metadata"]["name"])


class CiliumTest(unittest.TestCase):
    def render(self, *values):
        docs = render(
            "platform/network/cilium", "cilium", "kube-system", ("values.yaml", *values), ["cilium-1.20.6.tgz"]
        )
        config = of_kind(docs, "ConfigMap")["cilium-config"]["data"]
        agent = of_kind(docs, "DaemonSet")["cilium"]["spec"]["template"]["spec"]
        main = next(c for c in agent["containers"] if c["name"] == "cilium-agent")
        return config, set(main["securityContext"]["capabilities"]["add"])

    def test_prod_listens_on_the_system_nodes(self):
        config, capabilities = self.render("values-prod.yaml")
        _, base = self.render()
        self.assertEqual(config["gateway-api-hostnetwork-enabled"], "true")
        self.assertEqual(config["gateway-api-hostnetwork-nodelabelselector"], "node-role.kubernetes.io/control-plane=")
        # port 443 is privileged
        self.assertEqual(config["envoy-keep-cap-netbindservice"], "true")
        self.assertEqual(capabilities, base | {"NET_BIND_SERVICE"})


if __name__ == "__main__":
    unittest.main()
