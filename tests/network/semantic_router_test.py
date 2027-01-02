#!/usr/bin/env python3
"""Checks the chart of the semantic cache routers (005 T047): static files, then a render with helm and kyverno."""

import pathlib
import re
import subprocess
import tempfile
import unittest

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
CHART = ROOT / "platform" / "network" / "semantic-router"
GATEWAY = ROOT / "apps" / "gateway"
OWNER = "gateway.envoyproxy.io/owning-gateway-name"
NAMESPACE_KEY = "kubernetes.io/metadata.name"
NAME = "app.kubernetes.io/name"
INSTANCE = "app.kubernetes.io/instance"
CLAIM = "router-models"
ON = ("--set", "enabled=true", "--set", f"models.existingClaim={CLAIM}")
INDEXER = {"namespaceSelector": {"matchLabels": {NAMESPACE_KEY: "indexer"}},
           "podSelector": {"matchLabels": {NAME: "indexer"}}}
API = {"protocol": "TCP", "port": 8080}
IMAGE = re.compile(r"ghcr\.io/vllm-project/semantic-router/extproc:v0\.5\.0@sha256:[0-9a-f]{64}")


def load(path):
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def settings():
    return load(GATEWAY / "semantic-cache.yaml")


def helm(chart, namespace, *options):
    args = ["helm", "template", "release", str(chart), "--namespace", namespace, *options]
    return subprocess.run(args, capture_output=True, encoding="utf-8", check=False)


def render(chart, namespace, *options):
    result = helm(chart, namespace, *options)
    if result.returncode:
        raise AssertionError(result.stderr)
    return [doc for doc in yaml.safe_load_all(result.stdout) if doc]


def kind(docs, name):
    return {d["metadata"]["name"]: d for d in docs if d["kind"] == name}


class Static(unittest.TestCase):
    def test_the_chart_is_complete(self):
        for name in ["Chart.yaml", "values.yaml", "network-policy.yaml", "README.md",
                     "templates/network-policy.yaml", "templates/router.yaml"]:
            self.assertTrue((CHART / name).is_file(), f"{name} is missing")

    def test_disabled_by_default_and_in_every_profile(self):
        self.assertIs(load(CHART / "values.yaml")["enabled"], False)
        self.assertEqual(list(CHART.glob("values-*.yaml")), [])
        for path in (ROOT / "clusters").rglob("*.yaml"):
            self.assertNotIn("semantic-router", path.read_text(encoding="utf-8"), path)

    def test_one_router_per_department_of_the_gateway(self):
        values, cache = load(CHART / "values.yaml"), settings()
        self.assertEqual(values["departments"], cache["departments"])
        self.assertEqual(values["port"], cache["router"]["port"])
        self.assertEqual(cache["router"]["namespace"], "semantic-cache")

    def test_the_image_is_pinned_by_digest(self):
        self.assertRegex(load(CHART / "values.yaml")["image"], rf"\A{IMAGE.pattern}\Z")

    def test_only_the_cache_gateway_and_the_indexer_connect_and_nothing_leaves(self):
        policy = load(CHART / "network-policy.yaml")["spec"]
        self.assertEqual(policy["podSelector"], {"matchLabels": {NAME: "semantic-router"}})
        self.assertEqual(policy["policyTypes"], ["Ingress", "Egress"])
        self.assertEqual(policy["egress"], [])
        peer = {"namespaceSelector": {"matchLabels": {NAMESPACE_KEY: "envoy-gateway-system"}},
                "podSelector": {"matchLabels": {OWNER: "models-cache"}}}
        port = {"protocol": "TCP", "port": settings()["router"]["port"]}
        self.assertEqual(policy["ingress"], [{"from": [peer], "ports": [port]}, {"from": [INDEXER], "ports": [API]}])

    def test_the_indexer_reaches_the_routers(self):
        egress = load(ROOT / "apps" / "indexer" / "network-policy.yaml")["spec"]["egress"]
        peer = {"namespaceSelector": {"matchLabels": {NAMESPACE_KEY: "semantic-cache"}},
                "podSelector": {"matchLabels": {NAME: "semantic-router"}}}
        self.assertIn({"to": [peer], "ports": [API]}, egress)

    def test_the_management_api_listens_for_the_flush(self):
        template = (CHART / "templates" / "router.yaml").read_text(encoding="utf-8")
        for part in ["--enable-api=true", "--api-bind=0.0.0.0", "--api-port=8080",
                     '{name: VLLM_SR_MANAGEMENT_INTERNAL_LISTENER, value: "true"}',
                     "{name: api, port: 8080, targetPort: api}", "{name: api, containerPort: 8080}"]:
            self.assertIn(part, template)
        self.assertNotIn("--enable-api=false", template)

    def test_qwen_admits_the_cache_gateway(self):
        app = load(ROOT / "clusters" / "prod" / "apps" / "qwen-shared.yaml")
        peers = app["spec"]["source"]["helm"]["valuesObject"]["network"]["ingressFrom"]
        self.assertIn({"namespaceSelector": {"matchLabels": {NAMESPACE_KEY: "envoy-gateway-system"}},
                       "podSelector": {"matchLabels": {OWNER: "models-cache"}}}, peers)


class Rendered(unittest.TestCase):
    """Needs helm and kyverno."""

    @classmethod
    def setUpClass(cls):
        cls.docs = render(CHART, "semantic-cache", *ON)
        cls.gateway = render(GATEWAY / "chart", "envoy-gateway-system", "-f", str(GATEWAY / "routes.yaml"),
                             "--set", "semanticCache.enabled=true")
        cls.names = [f"semantic-cache-router-{d}" for d in settings()["departments"]]

    def test_nothing_is_rendered_by_default(self):
        self.assertEqual(render(CHART, "semantic-cache"), [])

    def test_enabling_needs_the_claim_with_the_models(self):
        result = helm(CHART, "semantic-cache", "--set", "enabled=true")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("models.existingClaim", result.stderr)

    def test_the_gateway_finds_every_router(self):
        services, deployments = kind(self.docs, "Service"), kind(self.docs, "Deployment")
        self.assertEqual(sorted(services), sorted(self.names))
        self.assertEqual(sorted(deployments), sorted(self.names))
        configs = kind(self.gateway, "ConfigMap")
        backends = kind(self.gateway, "Backend")
        for name in self.names:
            (endpoint,) = backends[name]["spec"]["endpoints"]
            self.assertEqual(endpoint["fqdn"]["hostname"], f"{name}.semantic-cache.svc.cluster.local")
            port, api = services[name]["spec"]["ports"]
            self.assertEqual(port["port"], endpoint["fqdn"]["port"])
            self.assertEqual(api["port"], 8080)
            template = deployments[name]["spec"]["template"]
            self.assertEqual(template["metadata"]["labels"], {NAME: "semantic-router", INSTANCE: name})
            self.assertEqual(services[name]["spec"]["selector"], {NAME: "semantic-router", INSTANCE: name})
            mounted = [v["configMap"]["name"] for v in template["spec"]["volumes"] if "configMap" in v]
            self.assertEqual(mounted, [name])
            self.assertEqual(configs[name]["metadata"]["namespace"], "semantic-cache")

    def test_the_router_reads_the_configuration_of_its_department(self):
        for deployment in kind(self.docs, "Deployment").values():
            (container,) = deployment["spec"]["template"]["spec"]["containers"]
            self.assertRegex(container["image"], rf"\A{IMAGE.pattern}\Z")
            self.assertEqual(container["args"], [
                "--config=/app/router-config/config.yaml", "--gateway=extproc", "--port=50051",
                "--secure=false", "--enable-api=true", "--api-bind=0.0.0.0", "--api-port=8080", "--metrics-port=0"])
            mounts = {m["mountPath"]: m for m in container["volumeMounts"]}
            # A subPath mount would never receive the new index revision.
            self.assertNotIn("subPath", mounts["/app/router-config"])
            self.assertTrue(mounts["/app/models/model-runtime"]["readOnly"])
            self.assertIn({"name": "HF_HUB_OFFLINE", "value": "1"}, container["env"])

    def test_pods_are_restricted(self):
        for deployment in kind(self.docs, "Deployment").values():
            pod = deployment["spec"]["template"]["spec"]
            self.assertIs(pod["automountServiceAccountToken"], False)
            self.assertEqual(pod["securityContext"]["seccompProfile"], {"type": "RuntimeDefault"})
            (container,) = pod["containers"]
            security = container["securityContext"]
            self.assertIs(security["readOnlyRootFilesystem"], True)
            self.assertIs(security["allowPrivilegeEscalation"], False)
            self.assertEqual(security["capabilities"], {"drop": ["ALL"]})

    def test_the_policy_is_rendered(self):
        self.assertEqual([d["spec"] for d in self.docs if d["kind"] == "NetworkPolicy"],
                         [load(CHART / "network-policy.yaml")["spec"]])

    def test_the_cluster_policies_admit_the_pods(self):
        with tempfile.NamedTemporaryFile("w", suffix=".yaml") as pods:
            yaml.safe_dump_all(kind(self.docs, "Deployment").values(), pods)
            pods.flush()
            rules = [ROOT / "policies" / "images" / "public-images.yaml",
                     *sorted((ROOT / "policies" / "pods").glob("*.yaml")),
                     ROOT / "policies" / "secrets" / "secrets-in-env.yaml"]
            for rule in rules:
                result = subprocess.run(["kyverno", "apply", str(rule), "--resource", pods.name],
                                        capture_output=True, encoding="utf-8", check=False)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertRegex(result.stdout, r"pass: [1-9]\d*, fail: 0, warn: 0, error: 0", str(rule))


if __name__ == "__main__":
    unittest.main()
