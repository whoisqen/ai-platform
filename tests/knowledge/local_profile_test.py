#!/usr/bin/env python3
"""Search and indexer of the local demo: offline render, token check, network, memory and image tags."""

import json
import pathlib
import subprocess
import tempfile
import unittest

import yaml

REPO = pathlib.Path(__file__).resolve().parents[2]
CHARTS = {"indexer": REPO / "apps/indexer/chart", "mcp": REPO / "apps/mcp-servers/chart"}
POLICIES = ["policies/pods/disallow-privileges.yaml", "policies/pods/require-limits.yaml",
            "policies/pods/require-non-root.yaml", "policies/secrets/secrets-in-env.yaml",
            "policies/secrets/secrets-in-configmaps.yaml"]
REGISTRY = "10.5.0.230:5000/"


def render(name):
    result = subprocess.run(["helm", "template", name, str(CHARTS[name]), "--namespace", name],
                            capture_output=True, encoding="utf-8", check=False)
    if result.returncode:
        raise AssertionError(result.stderr)
    return [d for d in yaml.safe_load_all(result.stdout) if d]


def find(docs, kind, name):
    (doc,) = [d for d in docs if d["kind"] == kind and d["metadata"]["name"] == name]
    return doc


def pod(docs, name):
    return find(docs, "Deployment", name)["spec"]["template"]["spec"]


def env(docs, name):
    return {e["name"]: e for e in pod(docs, name)["containers"][0]["env"]}


def tag(image):
    result = subprocess.run(["bash", str(REPO / "scripts/local/chat-images.sh"), "tag", image],
                            capture_output=True, encoding="utf-8", check=True)
    return result.stdout.strip()


class ProfileTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.indexer, cls.mcp = render("indexer"), render("mcp")

    def test_search_checks_the_keycloak_token(self):
        for name in ("mcp-search", "mcp-calc"):
            values = env(self.mcp, name)
            self.assertEqual(values["MCP_OIDC_ISSUER"]["value"], "https://keycloak.localhost:8443/realms/platform")
            self.assertEqual(values["MCP_OIDC_JWKS_URL"]["value"],
                             "http://keycloak.keycloak.svc:8080/realms/platform/protocol/openid-connect/certs")
            self.assertEqual(values["MCP_OIDC_AUDIENCE"]["value"], "chat")

    def test_search_reads_and_the_indexer_writes_with_different_keys(self):
        search = env(self.mcp, "mcp-search")["QDRANT_API_KEY"]["valueFrom"]["secretKeyRef"]
        indexer = env(self.indexer, "indexer")["QDRANT_API_KEY"]["valueFrom"]["secretKeyRef"]
        self.assertEqual(search, {"name": "search", "key": "qdrant-api-key"})
        self.assertEqual(indexer, {"name": "indexer", "key": "qdrant-api-key"})

    def test_each_folder_belongs_to_its_department(self):
        sources = json.loads(find(self.indexer, "ConfigMap", "indexer")["data"]["sources.json"])["sources"]
        self.assertEqual({s["root"]: s["groups"] for s in sources},
                         {"/data/support": ["support"], "/data/sales": ["sales"]})

    def test_one_replica_and_small_memory(self):
        limits = {}
        for docs in (self.indexer, self.mcp):
            for d in docs:
                if d["kind"] == "Deployment":
                    self.assertEqual(d["spec"]["replicas"], 1)
                    (c,) = d["spec"]["template"]["spec"]["containers"]
                    limits[d["metadata"]["name"]] = c["resources"]["limits"]["memory"]
        self.assertEqual(limits, {"indexer": "128Mi", "embeddings": "1536Mi", "mcp-search": "128Mi", "mcp-calc": "128Mi"})

    def test_network_is_closed_by_default(self):
        for docs in (self.indexer, self.mcp):
            covered = [d["spec"]["podSelector"]["matchLabels"] for d in docs if d["kind"] == "NetworkPolicy"]
            for d in docs:
                if d["kind"] == "Deployment":
                    labels = d["spec"]["template"]["metadata"]["labels"]
                    self.assertTrue(any(c.items() <= labels.items() for c in covered), d["metadata"]["name"])
        search = find(self.mcp, "NetworkPolicy", "mcp-search")["spec"]["ingress"]
        self.assertEqual([t["namespaceSelector"]["matchLabels"]["kubernetes.io/metadata.name"]
                          for r in search for t in r["from"]], ["librechat", "model-tests"])

    def test_the_reviewed_network_rules_are_applied_unchanged(self):
        for docs, path in ((self.indexer, "apps/indexer/network-policy.yaml"), (self.mcp, "apps/mcp-servers/network-policy.yaml")):
            for reviewed in yaml.safe_load_all((REPO / path).read_text(encoding="utf-8")):
                self.assertIn(reviewed, docs)

    def test_policies_accept_every_object(self):
        with tempfile.NamedTemporaryFile("w", suffix=".yaml") as objects:
            yaml.safe_dump_all([d for d in self.indexer + self.mcp if d["kind"] == "Deployment"], objects)
            objects.flush()
            for policy in POLICIES:
                result = subprocess.run(["kyverno", "apply", str(REPO / policy), "--resource", objects.name],
                                        capture_output=True, encoding="utf-8", check=False)
                self.assertRegex(result.stdout, r"fail: 0, warn: 0, error: 0", policy)

    def test_images_are_pinned_and_follow_the_sources(self):
        images = [c["image"] for d in self.indexer + self.mcp if d["kind"] == "Deployment"
                  for c in d["spec"]["template"]["spec"].get("initContainers", []) + d["spec"]["template"]["spec"]["containers"]]
        for image in images:
            self.assertTrue(image.startswith(REGISTRY), image)
        for name in ("indexer", "mcp-servers", "demo-data"):
            self.assertIn(f"{REGISTRY}{name}:{tag(name)}", images)

    def test_embeddings_use_the_image_of_the_chat_model(self):
        app = (REPO / "clusters/local/apps/local-chat.yaml").read_text(encoding="utf-8")
        self.assertIn("llamacpp: " + pod(self.indexer, "embeddings")["containers"][0]["image"] + "\n", app)

    def test_applications(self):
        for name, path, namespace in (("indexer", "apps/indexer/chart", "indexer"), ("mcp", "apps/mcp-servers/chart", "mcp")):
            app = yaml.safe_load((REPO / f"clusters/local/apps/{name}.yaml").read_text(encoding="utf-8"))
            self.assertEqual((app["spec"]["source"]["path"], app["spec"]["destination"]["namespace"]), (path, namespace))


if __name__ == "__main__":
    unittest.main()
