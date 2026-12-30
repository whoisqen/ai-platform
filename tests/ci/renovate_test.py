#!/usr/bin/env python3
"""Checks that renovate.json covers every pinned chart, image and provider (offline)."""

import json
import pathlib
import re
import subprocess
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
CONFIG = ROOT / "renovate.json"
DIGEST = re.compile(r"(?:sha256:|\bsha: )([0-9a-f]{64})")

# Image pins that only a custom manager can read: (file, image).
CUSTOM_PINS = {
    ("platform/delivery/argocd/values.yaml", "quay.io/argoproj/argocd"),
    ("platform/delivery/argocd/values.yaml", "docker.io/library/redis"),
    ("platform/data/postgres/values.yaml", "ghcr.io/cloudnative-pg/cloudnative-pg"),
    ("platform/data/postgres/values.yaml", "ghcr.io/cloudnative-pg/postgresql"),
    ("platform/data/neo4j/templates/statefulset.yaml", "docker.io/library/neo4j"),
    ("platform/data/qdrant/values.yaml", "docker.io/qdrant/qdrant"),
    ("platform/data/storage/local/values.yaml", "docker.io/rancher/local-path-provisioner"),
    ("platform/data/storage/local/values.yaml", "docker.io/library/busybox"),
    ("platform/data/storage/prod/values.yaml", "cr.eu-north1.nebius.cloud/mk8s/csi-mounted-fs-path"),
    ("platform/data/storage/prod/values.yaml", "registry.k8s.io/sig-storage/csi-external-health-monitor-controller"),
    ("platform/data/storage/prod/values.yaml", "registry.k8s.io/sig-storage/csi-node-driver-registrar"),
    ("platform/data/storage/prod/values.yaml", "registry.k8s.io/sig-storage/livenessprobe"),
    ("platform/data/storage/prod/values.yaml", "registry.k8s.io/sig-storage/csi-provisioner"),
    ("platform/gpu/keda/values.yaml", "ghcr.io/kedacore/keda"),
    ("platform/gpu/keda/values.yaml", "ghcr.io/kedacore/keda-metrics-apiserver"),
    ("platform/gpu/keda/values.yaml", "ghcr.io/kedacore/keda-admission-webhooks"),
    ("platform/gpu/cluster-autoscaler/values.yaml", "registry.k8s.io/autoscaling/cluster-autoscaler"),
    ("platform/gpu/cluster-autoscaler/values.yaml", "registry.k8s.io/kwok/kwok"),
    ("platform/gpu/gpu-operator/values.yaml", "nvcr.io/nvidia/gpu-operator"),
    ("platform/gpu/gpu-operator/values.yaml", "nvcr.io/nvidia/k8s-device-plugin"),
    ("platform/gpu/gpu-operator/values.yaml", "nvcr.io/nvidia/k8s/dcgm-exporter"),
    ("platform/gpu/gpu-operator/values.yaml", "nvcr.io/nvidia/cloud-native/k8s-driver-manager"),
    ("platform/gpu/gpu-operator/values.yaml", "registry.k8s.io/nfd/node-feature-discovery"),
    ("platform/monitoring/alertmanager/values.yaml", "quay.io/prometheus/alertmanager"),
    ("platform/monitoring/alertmanager/values.yaml", "docker.io/mendhak/http-https-echo"),
    ("platform/monitoring/grafana/values.yaml", "docker.io/grafana/grafana"),
    ("platform/monitoring/loki/values.yaml", "docker.io/grafana/loki"),
    ("platform/monitoring/prometheus/values.yaml", "registry.k8s.io/kube-state-metrics/kube-state-metrics"),
    ("platform/monitoring/prometheus/values.yaml", "quay.io/prometheus/prometheus"),
    ("platform/security/external-secrets/values.yaml", "ghcr.io/external-secrets/external-secrets"),
    ("platform/security/external-secrets/values.yaml", "ghcr.io/stakater/reloader"),
    ("platform/security/kyverno/values.yaml", "ghcr.io/kyverno/kyvernopre"),
    ("platform/security/kyverno/values.yaml", "ghcr.io/kyverno/kyverno"),
    ("platform/security/kyverno/values.yaml", "ghcr.io/kyverno/readiness-checker"),
    ("platform/delivery/example/values.yaml", "docker.io/library/busybox"),
    ("platform/security/openbao/values.yaml", "quay.io/openbao/openbao"),
    ("serving/chart/values.yaml", "docker.io/vllm/vllm-openai"),
    ("serving/chart/values.yaml", "ghcr.io/ggml-org/llama.cpp"),
    ("serving/chart/values.yaml", "ghcr.io/llm-d/llm-d-inference-sim"),
    ("serving/chart/values.yaml", "docker.io/library/busybox"),
    ("serving/weights/values.yaml", "docker.io/curlimages/curl"),
    ("Makefile", "docker.io/qdrant/qdrant"),
    ("Makefile", "docker.io/library/neo4j"),
    ("scripts/local/git.sh", "quay.io/argoproj/argocd"),
    ("scripts/local/registry.sh", "docker.io/library/registry"),
    ("scripts/local/up.sh", "ghcr.io/siderolabs/talos"),
    ("scripts/local/up.sh", "docker.io/library/registry"),
    ("scripts/local/up.sh", "docker.io/library/busybox"),
    ("scripts/local/up.sh", "ghcr.io/siderolabs/kubelet"),
    ("scripts/local/up.sh", "registry.k8s.io/kube-apiserver"),
    ("scripts/local/up.sh", "registry.k8s.io/kube-controller-manager"),
    ("scripts/local/up.sh", "registry.k8s.io/kube-scheduler"),
    ("scripts/local/up.sh", "registry.k8s.io/etcd"),
    ("scripts/local/up.sh", "registry.k8s.io/coredns/coredns"),
    ("scripts/local/up.sh", "registry.k8s.io/pause"),
    ("scripts/local/up.sh", "kubernetes/kubernetes"),
    ("scripts/local/local_services_test.sh", "quay.io/argoproj/argocd"),
    ("scripts/local/local_services_test.sh", "docker.io/library/busybox"),
    (".github/workflows/image.yml", "moby/buildkit"),
    ("platform/network/agent-router/values.yaml", "docker.io/envoyproxy/ai-gateway-extproc"),
    ("platform/network/agent-router/values.yaml", "docker.io/envoyproxy/ai-gateway-controller"),
    ("apps/gateway/chart/values.yaml", "docker.io/envoyproxy/envoy"),
    ("apps/librechat/chart/values.yaml", "ghcr.io/danny-avila/librechat"),
    ("apps/librechat/chart/values.yaml", "docker.io/library/mongo"),
    ("platform/data/backup/values.yaml", "docker.io/library/mongo"),
    ("platform/network/ingress/values.yaml", "quay.io/jetstack/cert-manager-controller"),
    ("platform/network/ingress/values.yaml", "quay.io/jetstack/cert-manager-acmesolver"),
    ("platform/network/ingress/values.yaml", "quay.io/jetstack/cert-manager-webhook"),
    ("platform/network/ingress/values.yaml", "quay.io/jetstack/cert-manager-cainjector"),
}

def tracked():
    out = subprocess.run(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
        cwd=ROOT, check=True, capture_output=True, encoding="utf-8",
    ).stdout
    return [p for p in out.split("\0") if p and (ROOT / p).is_file()]


def fixture(path):
    return "tests" in path.split("/")[:-1]


def to_python(expression):
    return re.sub(r"\(\?<(?![=!])", "(?P<", expression)


def extract(config, paths):
    """Applies the custom regex managers the way Renovate does, one file at a time."""
    found = []
    for manager in config["customManagers"]:
        patterns = [re.compile(p.strip("/")) for p in manager["managerFilePatterns"]]
        for path in paths:
            if fixture(path) or not any(p.search(path) for p in patterns):
                continue
            text = (ROOT / path).read_text(encoding="utf-8")
            for expression in manager["matchStrings"]:
                for match in re.finditer(to_python(expression), text):
                    groups = match.groupdict()
                    name = groups.get("depName") or manager["depNameTemplate"]
                    digest = groups.get("currentDigest") or ""
                    position = match.start("currentValue")
                    found.append((path, name, groups["currentValue"], digest[-64:], position))
    return found


class RenovateConfigTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.config = json.loads(CONFIG.read_text(encoding="utf-8"))
        cls.paths = tracked()
        cls.found = extract(cls.config, cls.paths)

    def rules(self, **wanted):
        return [r for r in self.config["packageRules"] if all(r.get(k) == v for k, v in wanted.items())]

    def test_presets_keep_digests_and_exact_versions(self):
        for preset in ("config:recommended", "docker:pinDigests", "helpers:pinGitHubActionDigests"):
            self.assertIn(preset, self.config["extends"])
        self.assertEqual(self.config["rangeStrategy"], "pin")
        self.assertNotIn('"automerge": true', CONFIG.read_text(encoding="utf-8"))

    def test_only_charts_images_providers_and_tools_are_managed(self):
        self.assertEqual(
            sorted(self.config["enabledManagers"]),
            ["custom.regex", "dockerfile", "github-actions", "helmv3", "mise", "terraform"],
        )

    def test_major_and_minor_updates_of_a_group_share_a_pull_request(self):
        for rule in self.config["packageRules"]:
            if "groupName" in rule:
                self.assertIs(rule.get("separateMajorMinor"), False, rule["groupName"])

    def test_expressions_are_re2_compatible(self):
        for manager in self.config["customManagers"]:
            for expression in manager["matchStrings"]:
                self.assertIsNone(re.search(r"\(\?<?[=!]|\\[1-9]", expression), expression)

    def test_custom_managers_extract_the_known_pins(self):
        self.assertLessEqual(CUSTOM_PINS, {(path, name) for path, name, *_ in self.found})

    def test_no_pin_is_extracted_twice(self):
        places = [(path, position) for path, _, _, digest, position in self.found if digest]
        self.assertEqual(len(places), len(set(places)))

    def test_every_image_digest_is_covered(self):
        covered = {(path, digest) for path, _, _, digest, _ in self.found}
        scope = re.compile(r"^(apps|platform|serving|clusters)/.*\.ya?ml$|^scripts/.*\.sh$|^\.github/workflows/")
        for path in self.paths:
            if fixture(path) or not scope.search(path):
                continue
            for digest in DIGEST.findall((ROOT / path).read_text(encoding="utf-8")):
                self.assertIn((path, digest), covered, f"{path}: unmanaged digest {digest[:12]}")

    def test_each_chart_with_dependencies_is_grouped_with_its_images(self):
        charts = [
            p.removesuffix("/Chart.yaml") for p in self.paths
            if p.startswith("platform/") and p.endswith("/Chart.yaml")
            and "\ndependencies:" in (ROOT / p).read_text(encoding="utf-8")
        ]
        self.assertTrue(charts)
        groups = {r["matchFileNames"][0]: r["groupName"] for r in self.config["packageRules"]
                  if "groupName" in r and "matchFileNames" in r}
        for chart in charts:
            self.assertIn(f"{chart}/**", groups)
        self.assertEqual(len(set(groups.values())), len(groups), "one pull request per chart")

    def test_kyverno_cli_moves_with_the_chart(self):
        rule = self.rules(matchDepNames=["kyverno"])[0]
        self.assertEqual(rule["groupName"], "kyverno")

    def test_providers_come_from_the_opentofu_registry(self):
        rule = self.rules(matchDatasources=["terraform-provider"])
        self.assertEqual(rule[0]["registryUrls"], ["https://registry.opentofu.org"])
        self.assertFalse(self.rules(matchDepTypes=["required_version"])[0]["enabled"])

    def test_monitoring_images_are_pinned_as_tag_and_digest(self):
        for path in ("platform/monitoring/grafana/values.yaml", "platform/monitoring/prometheus/values.yaml"):
            text = (ROOT / path).read_text(encoding="utf-8")
            self.assertIsNone(re.search(r"(?m)^\s+(sha|digest):", text), f"{path}: digest outside the tag")

    def test_validator_runs_on_the_node_pinned_in_mise(self):
        pinned = re.search(r'(?m)^node = "(\d+)\.(\d+)\.(\d+)"$', (ROOT / "mise.toml").read_text(encoding="utf-8"))
        self.assertIsNotNone(pinned, "mise.toml does not pin node")
        self.assertGreaterEqual(tuple(map(int, pinned.groups())), (24, 22, 3))
        recipe = (ROOT / "Makefile").read_text(encoding="utf-8").split("\nrenovate-validate:", 1)[1].split("\n\n", 1)[0]
        self.assertIn("mise exec node -- npx", recipe)

    def test_talos_bundled_images_keep_their_versions(self):
        rule = self.rules(matchFileNames=["scripts/local/up.sh"], enabled=False)[0]
        self.assertEqual(rule["matchUpdateTypes"], ["major", "minor", "patch"])
        self.assertEqual(
            set(rule["matchDepNames"]),
            {"registry.k8s.io/etcd", "registry.k8s.io/coredns/coredns", "registry.k8s.io/pause"},
        )

    def test_csi_sidecar_versions_follow_the_chart(self):
        rule = self.rules(matchFileNames=["platform/data/storage/prod/values.yaml"], enabled=False)[0]
        self.assertEqual(rule["matchUpdateTypes"], ["major", "minor", "patch"])
        self.assertEqual(rule["matchDepNames"], ["registry.k8s.io/sig-storage/**"])


if __name__ == "__main__":
    unittest.main()
