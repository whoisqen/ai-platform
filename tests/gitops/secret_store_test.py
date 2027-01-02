#!/usr/bin/env python3
"""Secret store wiring of prod: stores, per-namespace policies and roles, controllers and certificates (offline)."""

import hashlib
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
import urllib.request

import yaml

REPO = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "scripts" / "ci"))
import manifests  # noqa: E402
OPENBAO = REPO / "platform" / "security" / "openbao"
ESO = REPO / "platform" / "security" / "external-secrets"
ARCHIVES = {
    OPENBAO: {
        "openbao-0.30.9.tgz": (
            "https://github.com/openbao/openbao-helm/releases/download/openbao-0.30.9/openbao-0.30.9.tgz",
            "02663a5937d32ed7ac30d1979c7c33104a0d4802d6148cda9c7bdb8b187b6bf1",
        ),
    },
    ESO: {
        "external-secrets-3.0.0.tgz": (
            "https://github.com/external-secrets/external-secrets/releases/download/helm-chart-3.0.0/external-secrets-3.0.0.tgz",
            "94fd12937d82a2c26b809b1bf4b1d1425f89ee10d9e9ff420d45891f3cbed56a",
        ),
        "reloader-2.2.21.tgz": (
            "https://stakater.github.io/stakater-charts/reloader-2.2.21.tgz",
            "b2582810fd6b0e663d6a15097cde8f4e2c9208da759f1a09352ed077284489e4",
        ),
    },
}

# (namespace, Secret) -> path under secret/ that fills it.
SECRETS = {
    ("postgres", "keycloak-db"): "postgres/keycloak-db",
    ("postgres", "keycloak-db-backup"): "postgres/keycloak-db-backup",
    ("postgres", "langfuse-db"): "postgres/langfuse-db",
    ("postgres", "backup-s3"): "postgres/backup-s3",
    ("keycloak", "keycloak-db"): "postgres/keycloak-db",
    ("keycloak", "keycloak-admin"): "keycloak/keycloak-admin",
    ("keycloak", "keycloak-admin-client"): "keycloak/keycloak-admin-client",
    ("backup", "backup-s3"): "postgres/backup-s3",
    ("backup", "mongodb-backup"): "backup/mongodb-backup",
    ("monitoring", "grafana-oidc"): "monitoring/grafana-oidc",
    ("monitoring", "alertmanager-receivers"): "monitoring/alertmanager-receivers",
    ("datadog", "datadog-api-key"): "datadog/datadog-api-key",
    ("datadog", "datadog-cluster-agent-token"): "datadog/datadog-cluster-agent-token",
    ("argocd", "argocd-oidc"): "argocd/argocd-oidc",
    ("langfuse", "langfuse-core"): "langfuse/langfuse-core",
    ("langfuse", "langfuse-db"): "postgres/langfuse-db",
    ("langfuse", "langfuse-clickhouse"): "langfuse/langfuse-clickhouse",
    ("langfuse", "langfuse-redis"): "langfuse/langfuse-redis",
    ("langfuse", "langfuse-s3"): "langfuse/langfuse-s3",
    ("langfuse", "langfuse-s3-lifecycle"): "langfuse/langfuse-s3-lifecycle",
    ("librechat", "librechat"): "librechat/librechat",
    ("librechat", "librechat-mongodb"): "librechat/librechat-mongodb",
    ("qdrant", "qdrant-api-keys"): "qdrant/qdrant-api-keys",
    ("neo4j", "neo4j-auth"): "neo4j/neo4j-auth",
    ("model-tests", "model-release-github"): "model-tests/model-release-github",
    ("model-release", "model-release-github"): "model-release/model-release-github",
    ("night-shift", "argo-sso"): "night-shift/argo-sso",
}
NAMESPACES = sorted({namespace for namespace, _ in SECRETS})
# Referenced by prod renders but not delivered from OpenBao.
NOT_FROM_OPENBAO = {
    ("openbao", "openbao-unseal"): "unseals OpenBao itself",
    ("envoy-gateway-system", "ai-gateway-mcp-seed"): "needed by wave 4, before OpenBao",
    ("envoy-gateway-system", "ai-gateway-file-id-seed"): "needed by wave 4, before OpenBao",
    ("envoy-gateway-system", "envoy-gateway"): "written by the certgen Job of the chart",
    ("argocd", "argocd-redis"): "written by the init Job of the chart",
    ("keda", "kedaorg-certs"): "written by the KEDA operator",
}
# Charts whose Secrets prod needs although their Application does not render them with prod values.
EXTRA_CHARTS = (("platform/delivery/argocd", "argocd"), ("platform/data/backup", "backup"))
# Namespaces that an earlier sync wave already created.
EXISTING = {"postgres", "monitoring", "argocd"}
# Never watched by a controller that reads Secrets.
FORBIDDEN = {"openbao", "ingress", "kube-system", "external-secrets"}


def run(args):
    return subprocess.run(args, capture_output=True, encoding="utf-8", check=False)


def render(chart, release, namespace, *values):
    args = ["helm", "template", release, str(chart), "--namespace", namespace, "--include-crds"]
    for name in values:
        args += ["--values", str(chart / name)]
    result = run(args)
    if result.returncode:
        raise AssertionError(result.stderr)
    return [doc for doc in yaml.safe_load_all(result.stdout) if doc]


def kind(docs, name):
    return [doc for doc in docs if doc["kind"] == name]


def rules(policy):
    """Returns {path: capabilities} of one ACL policy."""
    found = re.findall(r'path "([^"]+)" \{\s*capabilities = \[([^\]]*)\]\s*\}', policy)
    return {path: set(re.findall(r"\w+", capabilities)) for path, capabilities in found}


class Rendered(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        (REPO / ".local").mkdir(exist_ok=True)
        work = tempfile.TemporaryDirectory(prefix="secret-store-", dir=REPO / ".local")
        cls.addClassCleanup(work.cleanup)
        cls.work = pathlib.Path(work.name)
        charts = {}
        for source, archives in ARCHIVES.items():
            chart = cls.work / source.name
            shutil.copytree(source, chart, ignore=shutil.ignore_patterns("charts"))
            (chart / "charts").mkdir()
            for name, (url, digest) in archives.items():
                with urllib.request.urlopen(url, timeout=60) as response:
                    data = response.read()
                if hashlib.sha256(data).hexdigest() != digest:
                    raise AssertionError(f"{name}: the chart archive changed")
                (chart / "charts" / name).write_bytes(data)
            charts[source] = chart
        cls.bao = render(charts[OPENBAO], "openbao", "openbao", "values.yaml", "values-prod.yaml")
        cls.eso = render(charts[ESO], "external-secrets", "external-secrets", "values.yaml", "values-prod.yaml")
        cls.eso_base = render(charts[ESO], "external-secrets", "external-secrets")
        cls.bao_local = render(charts[OPENBAO], "openbao", "openbao", "values.yaml", "values-local.yaml")
        (config,) = [d for d in kind(cls.bao, "ConfigMap") if d["metadata"]["name"] == "openbao-extra"]
        cls.bootstrap = config["data"]["bootstrap.hcl"]
        cls.policies = {
            name: rules(text)
            for name, text in re.findall(r'"sys/policies/acl/([\w-]+)"\s+data = \{\s+policy = <<EOT\n(.*?)\n\s*EOT', cls.bootstrap, re.S)
        }
        cls.roles = dict(re.findall(r'"auth/kubernetes/role/([\w-]+)"\s+data = \{(.*?)\}', cls.bootstrap, re.S))

    def apply(self, policies, resources, *options):
        (self.work / "policy.yaml").write_text(yaml.safe_dump_all(policies), encoding="utf-8")
        (self.work / "resource.yaml").write_text(yaml.safe_dump_all(resources), encoding="utf-8")
        return run(["kyverno", "apply", str(self.work / "policy.yaml"), "--resource", str(self.work / "resource.yaml"), *options])


def references(node, found):
    """Collects the names of the Secrets a manifest cannot start without."""
    if isinstance(node, dict):
        for key, value in node.items():
            if key in ("secretKeyRef", "secretRef") and isinstance(value, dict) and not value.get("optional"):
                found.add(value["name"])
            elif key == "secretName" and isinstance(value, str) and not node.get("optional"):
                found.add(value)
            elif key == "secret" and isinstance(value, dict) and "name" in value and not value.get("optional"):
                found.add(value["name"])
            elif isinstance(value, str):
                found.update(re.findall(r"\$([a-z0-9][a-z0-9.-]*):[A-Za-z]", value) if key == "oidc.config" else [])
            references(value, found)
    elif isinstance(node, list):
        for item in node:
            references(item, found)


class InventoryTest(unittest.TestCase):
    """The inventory above covers every Secret that the prod renders require."""

    def test_every_required_secret_is_listed(self):
        (REPO / ".local").mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="secret-inventory-", dir=REPO / ".local") as directory:
            work = pathlib.Path(directory)
            cache = REPO / ".local" / "manifests-cache" / "helm"
            helm = {f"HELM_{name}_HOME": str(cache / name.lower()) for name in ("CACHE", "CONFIG", "DATA")}
            with unittest.mock.patch.dict(os.environ, helm), unittest.mock.patch.object(manifests, "PROFILES", ("prod",)):
                checker = manifests.Checker(REPO, work)
                for top in manifests.COPIED:
                    shutil.copytree(REPO / top, work / "repo" / top, symlinks=True)
                checker.check_clusters()
                for chart, namespace in EXTRA_CHARTS:
                    values = [REPO / chart / name for name in ("values.yaml", "values-prod.yaml")]
                    options = [("--values", path.read_text(encoding="utf-8")) for path in values if path.is_file()]
                    checker.render(chart, "prod", namespace, namespace, options)
        self.assertEqual(checker.failures, [])
        required, produced = set(), set()
        for (_, _, namespace, _), result in checker.renders.items():
            for doc in filter(None, yaml.safe_load_all(result.stdout)):
                if doc["kind"] == "CustomResourceDefinition":
                    continue
                # A ClusterIssuer reads its Secret in the cluster resource namespace of cert-manager.
                own = "ingress" if doc["kind"] == "ClusterIssuer" else doc["metadata"].get("namespace", namespace)
                if doc["kind"] == "Secret":
                    produced.add((own, doc["metadata"]["name"]))
                elif doc["kind"] == "Certificate":
                    produced.add((own, doc["spec"]["secretName"]))
                else:
                    found = set()
                    references(doc, found)
                    required |= {(own, name) for name in found if name}
        for expected in (("keycloak", "keycloak-db"), ("argocd", "argocd-oidc"), ("datadog", "datadog-api-key")):
            self.assertIn(expected, required)
        self.assertEqual(sorted(required - produced - set(SECRETS) - set(NOT_FROM_OPENBAO)), [])


class StoreTest(Rendered):
    def stores(self):
        return {d["metadata"]["namespace"]: d for d in kind(self.bao, "SecretStore")}

    def test_one_store_per_consumer_namespace(self):
        stores = kind(self.bao, "SecretStore")
        self.assertEqual(sorted(d["metadata"]["namespace"] for d in stores), NAMESPACES)
        for namespace, store in self.stores().items():
            with self.subTest(namespace):
                vault = store["spec"]["provider"]["vault"]
                self.assertEqual(store["metadata"]["name"], "openbao")
                self.assertEqual(vault["server"], "https://openbao.openbao.svc:8200")
                self.assertEqual(vault["caProvider"], {"type": "Secret", "name": "openbao-ca", "key": "ca.crt"})
                self.assertEqual(vault["auth"]["kubernetes"]["role"], f"external-secrets-{namespace}")
                self.assertEqual(vault["auth"]["kubernetes"]["serviceAccountRef"],
                                 {"name": "external-secrets-openbao", "audiences": ["openbao"]})

    def test_role_is_bound_to_its_own_namespace_only(self):
        for namespace in NAMESPACES:
            with self.subTest(namespace):
                role = self.roles[f"external-secrets-{namespace}"]
                for line in ('bound_service_account_names = ["external-secrets-openbao"]',
                             f'bound_service_account_namespaces = ["{namespace}"]',
                             'audience = "openbao"', f'token_policies = ["external-secrets-{namespace}"]',
                             'token_ttl = "10m"'):
                    self.assertIn(line, role)

    def test_every_required_secret_is_readable_by_its_namespace(self):
        for (namespace, name), source in SECRETS.items():
            with self.subTest(namespace=namespace, secret=name):
                policy = self.policies[f"external-secrets-{namespace}"]
                exact = policy.get(f"secret/data/{source}")
                wildcard = policy.get(f"secret/data/{source.split('/')[0]}/*")
                self.assertEqual(exact or wildcard, {"read"})

    def test_no_reader_reaches_further_than_its_namespace_and_shared_paths(self):
        for namespace in NAMESPACES:
            with self.subTest(namespace):
                shared = {f"secret/data/{source}" for (consumer, _), source in SECRETS.items()
                          if consumer == namespace and not source.startswith(f"{namespace}/")}
                policy = self.policies[f"external-secrets-{namespace}"]
                self.assertEqual(set(policy), {f"secret/data/{namespace}/*"} | shared)
                self.assertEqual({frozenset(c) for c in policy.values()}, {frozenset({"read"})})

    def test_writer_can_enter_every_value_and_read_none(self):
        writer = self.policies["secrets-writer"]
        expected = {}
        for namespace in NAMESPACES:
            expected[f"secret/data/{namespace}/*"] = {"create", "update"}
            expected[f"secret/metadata/{namespace}/*"] = {"read", "list"}
        self.assertEqual(writer, expected)

    def test_admin_and_backup_policies_are_unchanged(self):
        self.assertFalse([p for p in self.policies["openbao-admin"] if p.startswith("secret/")])
        self.assertEqual(self.policies["openbao-backup"], {"sys/storage/raft/snapshot": {"read"}})

    def test_local_profile_gets_no_prod_consumers(self):
        self.assertFalse(kind(self.bao_local, "SecretStore") + kind(self.bao_local, "Certificate"))
        self.assertNotIn("external-secrets-keycloak", yaml.safe_dump(self.bao_local))

    def test_documented(self):
        text = (REPO / "docs" / "secrets.md").read_text(encoding="utf-8")
        for (namespace, name), source in SECRETS.items():
            with self.subTest(namespace=namespace, secret=name):
                self.assertRegex(text, rf"\| `{namespace}` \| `{name}` \| `{source}` \|")


class ControllerTest(Rendered):
    def controllers(self):
        """Returns {watched namespace: Deployment} of the External Secrets instances."""
        found = {}
        for deployment in kind(self.eso, "Deployment"):
            args = deployment["spec"]["template"]["spec"]["containers"][0].get("args", [])
            for arg in args:
                if arg.startswith("--namespace="):
                    namespace = arg.split("=", 1)[1]
                    self.assertNotIn(namespace, found)
                    found[namespace] = deployment
        return found

    def test_one_scoped_controller_per_namespace(self):
        self.assertEqual(sorted(self.controllers()), NAMESPACES)
        self.assertFalse(set(self.controllers()) & FORBIDDEN)
        self.assertFalse(kind(self.eso, "ClusterRole") + kind(self.eso, "ClusterRoleBinding"))
        self.assertEqual(len(kind(self.eso, "Deployment")), len(NAMESPACES) + 1)

    def test_controller_holds_secrets_only_in_its_namespace(self):
        bindings = {(d["metadata"]["namespace"], d["roleRef"]["name"]): d["subjects"] for d in kind(self.eso, "RoleBinding")}
        roles = kind(self.eso, "Role")
        for namespace, deployment in self.controllers().items():
            with self.subTest(namespace):
                account = deployment["spec"]["template"]["spec"]["serviceAccountName"]
                mine = [r for r in roles if any(
                    s["name"] == account for s in bindings.get((r["metadata"]["namespace"], r["metadata"]["name"]), []))]
                self.assertEqual({r["metadata"]["namespace"] for r in mine}, {namespace})
                token = [rule for r in mine for rule in r["rules"] if "serviceaccounts/token" in rule["resources"]]
                self.assertEqual([(t["resourceNames"], t["verbs"]) for t in token], [(["external-secrets-openbao"], ["create"])])
                accounts = [d for d in kind(self.eso, "ServiceAccount") if d["metadata"]["name"] == "external-secrets-openbao"
                            and d["metadata"]["namespace"] == namespace]
                self.assertEqual(len(accounts), 1)

    def test_crds_are_installed_once_and_kept(self):
        names = [d["metadata"]["name"] for d in kind(self.eso, "CustomResourceDefinition")]
        self.assertEqual(len(names), len(set(names)))
        self.assertTrue(names)

    def test_new_namespaces_are_created_and_never_pruned(self):
        created = {d["metadata"]["name"]: d for d in kind(self.eso, "Namespace")}
        self.assertEqual(sorted(created), sorted(set(NAMESPACES) - EXISTING))
        for doc in created.values():
            self.assertEqual(doc["metadata"]["annotations"]["argocd.argoproj.io/sync-options"], "Prune=false,Delete=false")

    def test_reloader_restarts_consumers_only(self):
        (deployment,) = [d for d in kind(self.eso, "Deployment") if d["metadata"]["name"] == "reloader"]
        (arg,) = [a for a in deployment["spec"]["template"]["spec"]["containers"][0]["args"] if a.startswith("--namespaces=")]
        watched = set(arg.split("=", 1)[1].split(","))
        self.assertEqual(watched, {"external-secrets", "postgres", "keycloak", "monitoring", "datadog", "langfuse",
                                   "librechat", "qdrant", "neo4j", "night-shift"})

    def test_prod_application_loads_the_consumers(self):
        app = yaml.safe_load((REPO / "clusters/prod/apps/external-secrets.yaml").read_text(encoding="utf-8"))
        self.assertEqual(app["spec"]["source"].get("helm", {}).get("valueFiles"), ["values.yaml", "values-prod.yaml"])

    def test_network_admits_every_controller_and_nothing_else(self):
        def selects(selector, labels):
            return selector.get("matchLabels", {}).items() <= labels.items()

        (server,) = [d for d in kind(self.bao, "NetworkPolicy") if d["metadata"]["name"] == "openbao"]
        peers = [peer for rule in server["spec"]["ingress"] for peer in rule["from"]
                 if peer["namespaceSelector"]["matchLabels"]["kubernetes.io/metadata.name"] == "external-secrets"]
        for namespace, deployment in self.controllers().items():
            with self.subTest(namespace):
                labels = deployment["spec"]["template"]["metadata"]["labels"]
                self.assertTrue([p for p in peers if selects(p["podSelector"], labels)])
                egress = [rule for d in kind(self.eso, "NetworkPolicy") if selects(d["spec"]["podSelector"], labels)
                          for rule in d["spec"]["egress"]]
                self.assertIn(8200, [port["port"] for rule in egress for port in rule["ports"]])
        for peer in peers:
            self.assertTrue(peer["podSelector"]["matchLabels"])

    def test_local_render_is_unchanged(self):
        self.assertEqual(len(kind(self.eso_base, "Deployment")), 2)
        self.assertFalse(kind(self.eso_base, "Namespace"))
        self.assertEqual({d["metadata"]["namespace"] for d in kind(self.eso_base, "Role")}, {"postgres", "external-secrets"})

    def test_cluster_policies_accept_the_workloads(self):
        policies = [doc for path in sorted((REPO / "policies").glob("p*/*.yaml")) + [REPO / "policies/images/public-images.yaml"]
                    if path.parent.name in ("pods", "images")
                    for doc in yaml.safe_load_all(path.read_text(encoding="utf-8")) if doc]
        result = self.apply(policies, kind(self.eso, "Deployment"))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertRegex(result.stdout, r"pass: [1-9]\d*, fail: 0, warn: 0, error: 0")


class CertificateTest(Rendered):
    def certificates(self):
        return {(d["metadata"].get("namespace", "openbao"), d["metadata"]["name"]): d["spec"]
                for d in kind(self.bao, "Certificate")}

    def test_internal_ca_lives_in_the_cert_manager_namespace(self):
        issuers = {d["metadata"]["name"]: d["spec"] for d in kind(self.bao, "ClusterIssuer")}
        self.assertEqual(issuers["openbao-selfsigned"], {"selfSigned": {}})
        self.assertEqual(issuers["openbao-ca"], {"ca": {"secretName": "openbao-internal-ca"}})
        ca = self.certificates()[("ingress", "openbao-internal-ca")]
        self.assertIs(ca["isCA"], True)
        self.assertEqual(ca["privateKey"]["rotationPolicy"], "Never")

    def test_server_certificate_has_the_names_of_the_server(self):
        spec = self.certificates()[("openbao", "openbao-tls")]
        self.assertEqual(spec["secretName"], "openbao-tls")
        self.assertEqual(spec["dnsNames"], ["openbao.openbao.svc", "openbao-0.openbao-internal"])
        self.assertEqual(spec["ipAddresses"], ["127.0.0.1"])
        self.assertIn("server auth", spec["usages"])
        self.assertEqual(spec["issuerRef"], {"kind": "ClusterIssuer", "name": "openbao-ca"})

    def test_every_consumer_gets_the_ca_without_a_server_certificate(self):
        certificates = self.certificates()
        for namespace in NAMESPACES:
            with self.subTest(namespace):
                spec = certificates[(namespace, "openbao-ca")]
                self.assertEqual(spec["secretName"], "openbao-ca")
                self.assertEqual(spec["usages"], ["client auth"])
                self.assertNotIn("dnsNames", spec)

    def test_only_the_server_namespace_may_request_a_server_certificate(self):
        admission = kind(self.bao, "ValidatingAdmissionPolicy") + kind(self.bao, "ValidatingAdmissionPolicyBinding")
        crd = {"apiVersion": "apiextensions.k8s.io/v1", "kind": "CustomResourceDefinition",
               "metadata": {"name": "certificates.cert-manager.io"},
               "spec": {"group": "cert-manager.io", "scope": "Namespaced", "names": {"kind": "Certificate", "plural": "certificates"},
                        "versions": [{"name": "v1", "served": True, "storage": True, "schema": {"openAPIV3Schema": {
                            "type": "object", "x-kubernetes-preserve-unknown-fields": True}}}]}}
        (self.work / "crd.yaml").write_text(yaml.safe_dump(crd), encoding="utf-8")
        issuer = {"kind": "ClusterIssuer", "name": "openbao-ca"}
        cases = (
            ("openbao", {"usages": ["server auth"]}, "pass"),
            ("keycloak", {"usages": ["client auth"]}, "pass"),
            ("keycloak", {"usages": ["server auth"]}, "fail"),
            ("keycloak", {"usages": []}, "fail"),
            ("keycloak", {}, "fail"),
            ("keycloak", {"usages": ["client auth"], "isCA": True}, "fail"),
        )
        for namespace, spec, expected in cases:
            with self.subTest(namespace=namespace, spec=spec):
                resource = {"apiVersion": "cert-manager.io/v1", "kind": "Certificate",
                            "metadata": {"name": "case", "namespace": namespace},
                            "spec": {"secretName": "case", "issuerRef": issuer, **spec}}
                result = self.apply(admission, [resource], "--crd-paths", str(self.work / "crd.yaml"))
                self.assertIn(f"{expected}: 1", result.stdout, result.stderr)


if __name__ == "__main__":
    unittest.main()
