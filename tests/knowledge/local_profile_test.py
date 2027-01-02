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


def render(name, *values):
    files = [arg for value in values for arg in ("--values", str(CHARTS[name] / value))]
    result = subprocess.run(["helm", "template", name, str(CHARTS[name]), "--namespace", name, *files],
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


def containers(docs):
    """Yields (namespace, pod labels, container) of every workload of a render."""
    for d in docs:
        if d["kind"] in ("Deployment", "Job"):
            template = d["spec"]["template"]
            for c in template["spec"].get("initContainers", []) + template["spec"]["containers"]:
                yield d["metadata"].get("namespace"), template["metadata"]["labels"], c


class Prod:
    """Checks that every prod render has to pass; SECRETS maps (namespace, Secret) to {key: (path, property)}."""

    def test_no_local_address_or_demo_data(self):
        text = yaml.safe_dump_all(self.docs)
        for word in ("10.5.0.", ".localhost", "local-", "demo"):
            self.assertNotIn(word, text)

    def test_images_are_pinned_by_digest(self):
        images = [c["image"] for _, _, c in containers(self.docs)]
        images += [d["spec"]["imageName"] for d in self.docs if d["kind"] == "Cluster"]
        for image in images:
            self.assertRegex(image, r"^ghcr\.io/[^@]+@sha256:(?!0{64})[0-9a-f]{64}$")

    def test_secrets_come_from_openbao(self):
        got = {}
        for d in self.docs:
            if d["kind"] != "ExternalSecret":
                continue
            spec = d["spec"]
            self.assertEqual((spec["secretStoreRef"], spec["refreshInterval"]),
                             ({"kind": "SecretStore", "name": "openbao"}, "1m"))
            where = (d["metadata"].get("namespace", self.namespace), spec["target"]["name"])
            got[where] = {e["secretKey"]: (e["remoteRef"]["key"], e["remoteRef"]["property"]) for e in spec["data"]}
        self.assertEqual(got, self.SECRETS)
        self.assertNotIn("Secret", [d["kind"] for d in self.docs])

    def test_every_secret_reference_is_filled(self):
        keys = {}
        for d in self.docs:
            if d["kind"] == "ExternalSecret":
                target = d["spec"]["target"]
                template = target.get("template", {}).get("data")
                keys[(d["metadata"].get("namespace", self.namespace), target["name"])] = set(
                    template or [e["secretKey"] for e in d["spec"]["data"]])
        for namespace, _, c in containers(self.docs):
            for e in c.get("env", []):
                ref = e.get("valueFrom", {}).get("secretKeyRef")
                if ref:
                    self.assertIn(ref["key"], keys.get((namespace or self.namespace, ref["name"]), set()), ref)

    def test_every_pod_has_a_network_policy(self):
        covered = [d["spec"]["podSelector"]["matchLabels"] for d in self.docs
                   if d["kind"] == "NetworkPolicy" and set(d["spec"]["policyTypes"]) == {"Ingress", "Egress"}]
        for _, labels, _ in containers(self.docs):
            self.assertTrue(any(c.items() <= labels.items() for c in covered), labels)

    def test_policies_accept_every_object(self):
        with tempfile.NamedTemporaryFile("w", suffix=".yaml") as objects:
            yaml.safe_dump_all([d for d in self.docs if d["kind"] in ("ConfigMap", "Deployment", "Job")], objects)
            objects.flush()
            for policy in POLICIES:
                result = subprocess.run(["kyverno", "apply", str(REPO / policy), "--resource", objects.name],
                                        capture_output=True, encoding="utf-8", check=False)
                self.assertRegex(result.stdout, r"fail: 0, warn: 0, error: 0", policy)


class ProdIndexerTest(Prod, unittest.TestCase):
    namespace = "indexer"
    SECRETS = {
        ("indexer", "indexer"): {"password": ("postgres/indexer-db", "password"),
                                 "qdrant": ("qdrant/qdrant-api-keys", "api-key"),
                                 "neo4j": ("neo4j/neo4j-auth", "auth")},
        ("postgres", "indexer-db"): {"username": ("postgres/indexer-db", "username"),
                                     "password": ("postgres/indexer-db", "password")},
    }

    @classmethod
    def setUpClass(cls):
        cls.docs = render("indexer", "values-prod.yaml")

    # The Secret of the indexer is composed by a template, so its keys differ from the remote ones.
    def test_the_template_builds_the_keys_the_indexer_reads(self):
        (secret,) = [d for d in self.docs if d["kind"] == "ExternalSecret" and d["spec"]["target"]["name"] == "indexer"]
        self.assertEqual(secret["spec"]["target"]["template"]["data"], {
            "database-url": "postgres://indexer:{{ .password | urlquery }}@indexer-db-rw.postgres.svc:5432/indexer?sslmode=require",
            "qdrant-api-key": "{{ .qdrant }}",
            "neo4j-password": '{{ .neo4j | trimPrefix "neo4j/" }}',
        })

    def test_only_the_indexer_runs_without_demo_documents(self):
        self.assertEqual([d["metadata"]["name"] for d in self.docs if d["kind"] == "Deployment"], ["indexer"])
        self.assertNotIn("initContainers", pod(self.docs, "indexer"))
        values = env(self.docs, "indexer")
        self.assertEqual(values["NEO4J_URL"]["value"], "http://neo4j.neo4j.svc:7474")
        self.assertEqual(values["EMBEDDINGS_URL"]["value"], "https://embeddings.example.test")

    def test_sources_and_model_are_placeholders(self):
        sources = json.loads(find(self.docs, "ConfigMap", "indexer")["data"]["sources.json"])["sources"]
        self.assertEqual([(s["type"], s["url"]) for s in sources], [("git", "https://git.example.test/documents.git")])
        self.assertEqual(env(self.docs, "indexer")["EMBEDDINGS_MODEL"]["value"], "example-embedding-model")

    def test_source_tokens_come_from_a_named_secret_only(self):
        self.assertNotIn("envFrom", pod(self.docs, "indexer")["containers"][0])
        docs = render("indexer", "values-prod.yaml")
        with tempfile.NamedTemporaryFile("w", suffix=".yaml") as profile:
            profile.write("sourceSecretName: indexer-sources\n")
            profile.flush()
            docs = render("indexer", "values-prod.yaml", profile.name)
        self.assertEqual(pod(docs, "indexer")["containers"][0]["envFrom"], [{"secretRef": {"name": "indexer-sources"}}])

    def test_source_egress_is_closed_until_addresses_are_given(self):
        def blocks(docs):
            return [t["ipBlock"]["cidr"] for d in docs if d["kind"] == "NetworkPolicy"
                    for r in d["spec"]["egress"] for t in r.get("to", []) if "ipBlock" in t]

        self.assertEqual(blocks(self.docs), [])
        with tempfile.NamedTemporaryFile("w", suffix=".yaml") as profile:
            profile.write("egress: {cidrs: [192.0.2.10/32]}\n")
            profile.flush()
            self.assertEqual(blocks(render("indexer", "values-prod.yaml", profile.name)), ["192.0.2.10/32"])


class ProdMcpTest(Prod, unittest.TestCase):
    namespace = "mcp"
    SECRETS = {
        ("mcp", "search"): {"qdrant-api-key": ("mcp/search", "qdrant-api-key")},
        ("mcp", "graph"): {"neo4j": ("neo4j/neo4j-auth", "auth")},
        ("mcp", "audit"): {"password": ("postgres/audit-db-writer", "password")},
        ("mcp", "audit-migrate"): {"password": ("postgres/audit-db", "password")},
        **{("postgres", name): {k: (f"postgres/{name}", k) for k in ("username", "password")}
           for name in ("audit-db", "audit-db-writer", "audit-db-archiver")},
    }

    @classmethod
    def setUpClass(cls):
        cls.docs = render("mcp", "values-prod.yaml")

    def test_one_deployment_and_service_per_server_without_the_imitations(self):
        names = ["mcp-search", "mcp-calc", "mcp-graph", "mcp-infra"]
        for kind in ("Deployment", "Service"):
            self.assertEqual([d["metadata"]["name"] for d in self.docs if d["kind"] == kind], ["mcp-audit", *names])

    def test_each_server_accepts_the_tokens_of_its_client(self):
        issuer = "https://sso.example.test/realms/platform"
        for name, audience in (("search", "chat"), ("calc", "chat"), ("graph", "agent-api"), ("infra", "agent-api")):
            values = env(self.docs, f"mcp-{name}")
            self.assertEqual((values["MCP_OIDC_ISSUER"]["value"], values["MCP_OIDC_AUDIENCE"]["value"]), (issuer, audience))

    def test_search_uses_the_model_of_the_indexer_and_a_reranker(self):
        search, indexer = env(self.docs, "mcp-search"), env(render("indexer", "values-prod.yaml"), "indexer")
        for name in ("EMBEDDINGS_URL", "EMBEDDINGS_MODEL", "EMBEDDINGS_MODEL_VERSION"):
            self.assertEqual(search[name], indexer[name])
        self.assertEqual(search["RERANK_URL"]["value"], "https://reranker.example.test")
        self.assertEqual(search["RERANK_MODEL"]["value"], "example-reranker-model")

    def test_graph_reads_neo4j(self):
        values = env(self.docs, "mcp-graph")
        self.assertEqual((values["NEO4J_URL"]["value"], values["NEO4J_USER"]["value"]), ("http://neo4j.neo4j.svc:7474", "neo4j"))
        self.assertEqual(values["NEO4J_PASSWORD"]["valueFrom"]["secretKeyRef"], {"name": "graph", "key": "neo4j-password"})
        (secret,) = [d for d in self.docs if d["kind"] == "ExternalSecret" and d["spec"]["target"]["name"] == "graph"]
        self.assertEqual(secret["spec"]["target"]["template"]["data"], {"neo4j-password": '{{ .neo4j | trimPrefix "neo4j/" }}'})

    # The Secret of graph is composed by a template, so its key differs from the remote one.
    def test_every_secret_reference_is_filled(self):
        super().test_every_secret_reference_is_filled()

    def test_only_infra_holds_a_token_and_only_of_the_read_role(self):
        for name in ("mcp-search", "mcp-calc", "mcp-graph", "mcp-infra"):
            self.assertIs(pod(self.docs, name)["automountServiceAccountToken"], False)
        self.assertEqual([d["metadata"]["name"] for d in self.docs if d["kind"] == "ServiceAccount"], ["mcp-infra"])
        binding = find(self.docs, "ClusterRoleBinding", "mcp-infra-agent-read")
        self.assertEqual(binding["roleRef"], {"apiGroup": "rbac.authorization.k8s.io", "kind": "ClusterRole", "name": "agent-read"})
        self.assertEqual(binding["subjects"], [{"kind": "ServiceAccount", "name": "mcp-infra", "namespace": "mcp"}])
        self.assertFalse([d for d in self.docs if d["kind"] in ("ClusterRole", "Role", "RoleBinding")])
        self.assertEqual(pod(self.docs, "mcp-infra")["serviceAccountName"], "mcp-infra")
        config = json.loads(find(self.docs, "ConfigMap", "mcp-infra")["data"]["infra.json"])
        self.assertEqual(config, {"environments": {"prod": {"kubernetes": {
            "url": "https://kubernetes.default.svc", "tokenFile": "/var/run/infra/token", "caFile": "/var/run/infra/ca.crt"}}}})
        self.assertEqual(env(self.docs, "mcp-infra")["MCP_INFRA_CONFIG"]["value"], "/config/infra.json")

    def test_the_collector_writes_and_a_job_of_the_owner_migrates(self):
        values = env(self.docs, "mcp-audit")
        self.assertEqual(values["AUDIT_DATABASE_URL"]["valueFrom"]["secretKeyRef"], {"name": "audit", "key": "database-url"})
        self.assertEqual(values["AUDIT_RELAY_SUBJECT"]["value"], "example-relay-subject")
        self.assertEqual(values["MCP_OIDC_AUDIENCE"]["value"], "agent-api")
        self.assertEqual(pod(self.docs, "mcp-audit")["containers"][0]["command"], ["/usr/local/bin/audit", "collector"])
        job = find(self.docs, "Job", "mcp-audit-migrate")
        self.assertEqual(job["metadata"]["annotations"]["argocd.argoproj.io/hook"], "Sync")
        (container,) = job["spec"]["template"]["spec"]["containers"]
        self.assertEqual(container["command"], ["/usr/local/bin/audit", "migrate"])
        self.assertEqual([e["valueFrom"]["secretKeyRef"]["name"] for e in container["env"]], ["audit-migrate"])
        for name, user in (("audit", "audit_collector"), ("audit-migrate", "audit_owner")):
            (secret,) = [d for d in self.docs if d["kind"] == "ExternalSecret" and d["spec"]["target"]["name"] == name]
            self.assertEqual(secret["spec"]["target"]["template"]["data"], {"database-url":
                f"postgres://{user}:{{{{ .password | urlquery }}}}@audit-db-rw.postgres.svc:5432/audit?sslmode=require"})

    def test_the_database_has_separate_roles_and_is_kept(self):
        cluster = find(self.docs, "Cluster", "audit-db")
        self.assertEqual(cluster["metadata"]["namespace"], "postgres")
        self.assertEqual(cluster["metadata"]["annotations"]["argocd.argoproj.io/sync-options"], "Prune=false,Delete=false")
        self.assertEqual(cluster["spec"]["bootstrap"]["initdb"]["owner"], "audit_owner")
        roles = {r["name"]: (r["login"], r.get("inRoles", []), r.get("passwordSecret", {}).get("name"))
                 for r in cluster["spec"]["managed"]["roles"]}
        self.assertEqual(roles, {
            "audit_writer": (False, [], None), "audit_archiver": (False, [], None),
            "audit_collector": (True, ["audit_writer"], "audit-db-writer"),
            "audit_archive": (True, ["audit_archiver"], "audit-db-archiver"),
        })

    def test_only_the_audit_programs_and_the_operator_reach_the_database(self):
        (rule,) = [r for r in find(self.docs, "NetworkPolicy", "audit-db")["spec"]["ingress"] if r["ports"] == [
            {"protocol": "TCP", "port": 5432}]]
        self.assertEqual([t["podSelector"]["matchLabels"]["app.kubernetes.io/name"] for t in rule["from"]],
                         ["mcp-audit", "mcp-audit-migrate", "mcp-audit-archive"])
        self.assertEqual(find(self.docs, "NetworkPolicy", "mcp-audit")["spec"]["ingress"], [])

    def test_infra_reaches_the_api_server_and_has_no_caller(self):
        self.assertEqual(find(self.docs, "NetworkPolicy", "mcp-infra")["spec"]["ingress"], [])
        # DNS and the issuer come from the reviewed rules, so these add only what a deployment needs.
        added = find(self.docs, "NetworkPolicy", "mcp-infra-api")["spec"]
        self.assertEqual((added["policyTypes"], added["egress"]), (["Egress"], [{"ports": [{"protocol": "TCP", "port": 6443}]}]))
        (rule,) = find(self.docs, "NetworkPolicy", "mcp-audit-database")["spec"]["egress"]
        self.assertEqual(rule["ports"], [{"protocol": "TCP", "port": 5432}])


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
