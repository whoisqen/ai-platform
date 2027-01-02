#!/usr/bin/env python3
"""Checks the Neo4j manifests without a cluster: static YAML, so Helm is not needed (007, T028)."""

import pathlib
import re
import subprocess
import tempfile
import unittest

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
CHART = ROOT / "platform" / "data" / "neo4j"
IMAGE = re.compile(r"docker\.io/library/neo4j:[0-9.]+-community@sha256:[0-9a-f]{64}")


def load():
    documents = []
    for file in sorted((CHART / "templates").glob("*.yaml")):
        # Prod-only and conditional; data_automation_prod_test.py renders it.
        if file.name == "external-secrets.yaml":
            continue
        text = file.read_text(encoding="utf-8")
        if "{{" in text:
            text = (CHART / "network-policy.yaml").read_text(encoding="utf-8")
        documents += [d for d in yaml.safe_load_all(text) if d]
    return documents


class Neo4j(unittest.TestCase):
    def setUp(self):
        self.documents = load()

    def one(self, kind):
        found = [d for d in self.documents if d["kind"] == kind]
        self.assertEqual(len(found), 1, kind)
        return found[0]

    def pod(self):
        return self.one("StatefulSet")["spec"]["template"]["spec"]

    def containers(self):
        return self.pod()["initContainers"] + self.pod()["containers"]

    def test_one_replica_with_a_volume(self):
        spec = self.one("StatefulSet")["spec"]
        self.assertEqual(spec["replicas"], 1)
        self.assertEqual([v["metadata"]["name"] for v in spec["volumeClaimTemplates"]], ["data"])

    def test_images_are_pinned_and_match_the_test(self):
        images = {c["image"] for c in self.containers()}
        self.assertEqual(len(images), 1)
        image = images.pop()
        self.assertRegex(image, IMAGE)
        self.assertIn(f"NEO4J_TEST_IMAGE := {image}\n", (ROOT / "Makefile").read_text(encoding="utf-8"))

    def test_hardened_containers(self):
        self.assertIs(self.pod()["securityContext"]["runAsNonRoot"], True)
        self.assertEqual(self.pod()["securityContext"]["seccompProfile"], {"type": "RuntimeDefault"})
        for container in self.containers():
            context = container["securityContext"]
            self.assertIs(context["readOnlyRootFilesystem"], True)
            self.assertIs(context["allowPrivilegeEscalation"], False)
            self.assertEqual(context["capabilities"], {"drop": ["ALL"]})
            self.assertEqual(sorted(container["resources"]["limits"]), ["cpu", "memory"])
        self.assertIs(self.one("ServiceAccount")["automountServiceAccountToken"], False)
        self.assertEqual(self.pod()["serviceAccountName"], self.one("ServiceAccount")["metadata"]["name"])

    def test_password_comes_from_a_secret_outside_git(self):
        env = {e["name"]: e for e in self.pod()["containers"][0]["env"]}
        self.assertEqual(env["NEO4J_AUTH"]["valueFrom"]["secretKeyRef"], {"name": "neo4j-auth", "key": "auth"})
        self.assertNotIn("Secret", [d["kind"] for d in self.documents])
        self.assertEqual(env["NEO4J_dbms_usage__report_enabled"]["value"], "false")

    def test_only_the_indexer_and_the_graph_server_connect(self):
        spec = self.one("NetworkPolicy")["spec"]
        self.assertEqual(spec["policyTypes"], ["Ingress", "Egress"])
        self.assertEqual(spec["egress"], [])
        self.assertEqual(len(spec["ingress"]), 1)
        clients = [(c["namespaceSelector"]["matchLabels"]["kubernetes.io/metadata.name"],
                    c["podSelector"]["matchLabels"]["app.kubernetes.io/name"]) for c in spec["ingress"][0]["from"]]
        self.assertEqual(clients, [("indexer", "indexer"), ("mcp", "mcp-graph")])
        self.assertEqual(spec["ingress"][0]["ports"], [{"protocol": "TCP", "port": 7474}])
        self.assertEqual(self.one("Service")["spec"]["ports"][0]["port"], 7474)

    def test_policies_admit_the_pod(self):
        rules = [ROOT / "policies" / "images" / "public-images.yaml", ROOT / "policies" / "secrets" / "secrets-in-env.yaml",
                 *sorted((ROOT / "policies" / "pods").glob("*.yaml"))]
        pod = {"apiVersion": "v1", "kind": "Pod", "metadata": {"name": "neo4j-0"}, "spec": self.pod()}
        with tempfile.TemporaryDirectory() as work:
            resource = pathlib.Path(work) / "pod.yaml"
            resource.write_text(yaml.safe_dump(pod), encoding="utf-8")
            for rule in rules:
                result = subprocess.run(["kyverno", "apply", str(rule), "--resource", str(resource)],
                                        capture_output=True, text=True)
                output = result.stdout + result.stderr
                self.assertEqual(result.returncode, 0, output)
                self.assertRegex(output, r"pass: [1-9][0-9]*, fail: 0, warn: 0, error: 0", rule.name)


if __name__ == "__main__":
    unittest.main()
