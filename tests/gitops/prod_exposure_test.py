#!/usr/bin/env python3
"""Prod exposure and identity: storage policy, gateway address, issuer, routes, ExternalSecrets and bootstrap runbook (offline, no cluster)."""

import hashlib
import json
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
    "cert-manager-v1.22.0.tgz": (
        ["cert-manager", "--repo", "https://charts.jetstack.io", "--version", "v1.22.0"],
        "32282a777ad6a5719960dc9792877520bfa209dd5344e27f642860f28bd19301",
    ),
    "grafana-15.7.1.tgz": (
        ["grafana", "--repo", "https://grafana-community.github.io/helm-charts", "--version", "15.7.1"],
        "828f6c8c34d18193ebe5af4a5132329463617bd7e1f357e70f65c9b704d6abf9",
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


def keycloak(*values):
    return render("platform/security/keycloak", "keycloak", "keycloak", ("values.yaml", *values))


def grafana(*values):
    return render(
        "platform/monitoring/grafana", "grafana", "monitoring", ("values.yaml", *values), ["grafana-15.7.1.tgz"]
    )


def ingress(*values, extra=()):
    # the prod Application turns cert-manager on
    return render(
        "platform/network/ingress", "ingress", "ingress", ("values.yaml", *values), ["cert-manager-v1.22.0.tgz"],
        ("--set", "cert-manager.enabled=true", *extra),
    )


class IssuerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.docs = ingress("values-prod.yaml")

    def test_certificate_fills_the_gateway_secret(self):
        issuer = of_kind(self.docs, "ClusterIssuer")["public-acme"]["spec"]
        self.assertTrue(issuer["acme"]["server"].startswith("https://"))
        # nodes have private addresses, so the HTTP challenge cannot reach them
        self.assertTrue(all("dns01" in solver for solver in issuer["acme"]["solvers"]))
        certificate = of_kind(self.docs, "Certificate")["gateway"]["spec"]
        listener = of_kind(self.docs, "Gateway")["platform"]["spec"]["listeners"][0]
        self.assertEqual(listener["port"], 443)
        self.assertEqual(certificate["secretName"], listener["tls"]["certificateRefs"][0]["name"])
        self.assertEqual(certificate["issuerRef"], {"name": "public-acme", "kind": "ClusterIssuer"})

    def test_certificate_names_every_route(self):
        names = set(of_kind(self.docs, "Certificate")["gateway"]["spec"]["dnsNames"])
        routes = [
            host
            for docs in (keycloak("values-prod.yaml"), grafana("values-prod.yaml"))
            for route in of_kind(docs, "HTTPRoute").values()
            for host in route["spec"]["hostnames"]
        ]
        self.assertEqual(sorted(routes), sorted(names))
        self.assertTrue(all(name.endswith(".example.test") for name in names), names)

    def test_issuer_is_one_value(self):
        spec = {"ca": {"secretName": "company-ca"}}
        docs = ingress("values-prod.yaml", extra=("--set-json", "issuer.spec=" + json.dumps(spec)))
        self.assertEqual(of_kind(docs, "ClusterIssuer")["public-acme"]["spec"]["ca"], spec["ca"])
        self.assertNotIn("acme", of_kind(docs, "ClusterIssuer")["public-acme"]["spec"])

    def test_cert_manager_can_reach_the_issuer(self):
        policy = of_kind(self.docs, "NetworkPolicy")["cert-manager-acme"]["spec"]
        labels = of_kind(self.docs, "Deployment")["cert-manager"]["spec"]["template"]["metadata"]["labels"]
        self.assertLessEqual(policy["podSelector"]["matchLabels"].items(), labels.items())
        self.assertEqual(policy["egress"][0]["ports"], [{"protocol": "TCP", "port": 443}])
        self.assertIn("10.0.0.0/8", policy["egress"][0]["to"][0]["ipBlock"]["except"])
        args = of_kind(self.docs, "Deployment")["cert-manager"]["spec"]["template"]["spec"]["containers"][0]["args"]
        self.assertIn("--dns01-recursive-nameservers-only=true", args)
        self.assertTrue(any(a.startswith("--dns01-recursive-nameservers=https://") for a in args), args)

    def test_other_profiles_have_no_public_issuer(self):
        for values in ((), ("values-local.yaml",)):
            docs = ingress(*values)
            self.assertFalse(of_kind(docs, "ClusterIssuer"))
            self.assertNotIn("cert-manager-acme", of_kind(docs, "NetworkPolicy"))


class RouteTest(unittest.TestCase):
    def check(self, docs, service, port):
        route = of_kind(docs, "HTTPRoute")[service]["spec"]
        self.assertEqual(route["parentRefs"], [{"name": "platform", "namespace": "ingress", "sectionName": "https"}])
        self.assertEqual(route["rules"][0]["backendRefs"], [{"name": service, "port": port}])
        self.assertEqual(of_kind(docs, "Service")[service]["spec"]["ports"][0]["port"], port)
        return route

    def test_keycloak_route_matches_the_issuer_address(self):
        docs = keycloak("values-prod.yaml")
        route = self.check(docs, "keycloak", 8080)
        env = of_kind(docs, "Deployment")["keycloak"]["spec"]["template"]["spec"]["containers"][0]["env"]
        hostname = next(e["value"] for e in env if e["name"] == "KC_HOSTNAME")
        self.assertEqual(hostname, f"https://{route['hostnames'][0]}")

    def test_grafana_route_is_allowed_from_the_gateway(self):
        docs = grafana("values-prod.yaml")
        self.check(docs, "grafana", 80)
        policy = of_kind(docs, "CiliumNetworkPolicy")["grafana-gateway"]["spec"]
        labels = of_kind(docs, "Deployment")["grafana"]["spec"]["template"]["metadata"]["labels"]
        self.assertLessEqual(policy["endpointSelector"]["matchLabels"].items(), labels.items())
        self.assertEqual(policy["ingress"][0]["fromEntities"], ["ingress"])
        self.assertEqual(policy["ingress"][0]["toPorts"][0]["ports"], [{"port": "3000", "protocol": "TCP"}])

    def test_grafana_has_no_route_without_a_hostname(self):
        docs = grafana()
        self.assertFalse(of_kind(docs, "HTTPRoute"))
        self.assertFalse(of_kind(docs, "CiliumNetworkPolicy"))


class ExternalSecretTest(unittest.TestCase):
    # (namespace, Secret) -> (path of docs/secrets.md, keys)
    KEYCLOAK = {
        ("postgres", "keycloak-db"): ("postgres/keycloak-db", ["username", "password"]),
        ("postgres", "keycloak-db-backup"): ("postgres/keycloak-db-backup", ["username", "password"]),
        ("keycloak", "keycloak-db"): ("postgres/keycloak-db", ["username", "password"]),
        ("keycloak", "keycloak-admin"): ("keycloak/keycloak-admin", ["username", "password"]),
        ("keycloak", "keycloak-admin-client"): ("keycloak/keycloak-admin-client", ["client-secret"]),
    }
    GRAFANA = {
        ("monitoring", "grafana-oidc"): (
            "monitoring/grafana-oidc",
            ["secret-key", "client-secret", "root-url", "auth-url", "token-url", "api-url", "jwks-url"],
        ),
    }

    def check(self, docs, expected, namespace):
        found = {}
        for doc in (d for d in docs if d["kind"] == "ExternalSecret"):
            spec = doc["spec"]
            key = (doc["metadata"].get("namespace", namespace), spec["target"]["name"])
            self.assertEqual(spec["secretStoreRef"], {"kind": "SecretStore", "name": "openbao"})
            self.assertEqual(spec["refreshInterval"], "1m")
            paths = {item["remoteRef"]["key"] for item in spec["data"]}
            self.assertEqual({i["secretKey"] for i in spec["data"]}, {i["remoteRef"]["property"] for i in spec["data"]})
            self.assertEqual(len(paths), 1)
            found[key] = (paths.pop(), [item["secretKey"] for item in spec["data"]])
        self.assertEqual(found, expected)

    def test_keycloak(self):
        docs = keycloak("values-prod.yaml")
        self.check(docs, self.KEYCLOAK, "keycloak")
        for doc in (d for d in docs if d["kind"] == "ExternalSecret"):
            if doc["spec"]["target"]["name"].startswith("keycloak-db"):
                template = doc["spec"]["target"]["template"]
                self.assertEqual(template["type"], "kubernetes.io/basic-auth")
                self.assertEqual(template["metadata"]["labels"]["cnpg.io/reload"], "true")

    def test_no_admin_client_secret_after_the_bootstrap(self):
        docs = render(
            "platform/security/keycloak", "keycloak", "keycloak", ("values.yaml", "values-prod.yaml"),
            extra=("--set", "adminClient.id="),
        )
        expected = {k: v for k, v in self.KEYCLOAK.items() if k[1] != "keycloak-admin-client"}
        self.check(docs, expected, "keycloak")

    def test_grafana(self):
        self.check(grafana("values-prod.yaml"), self.GRAFANA, "monitoring")

    def test_workloads_restart_on_a_new_value(self):
        for docs, name in ((keycloak("values-prod.yaml"), "keycloak"), (grafana("values-prod.yaml"), "grafana")):
            annotations = of_kind(docs, "Deployment")[name]["metadata"].get("annotations", {})
            self.assertEqual(annotations.get("reloader.stakater.com/auto"), "true", name)

    def test_other_profiles_have_none(self):
        for docs in (keycloak("values-local.yaml"), keycloak("values-ci.yaml"), grafana()):
            self.assertFalse([d for d in docs if d["kind"] == "ExternalSecret"])


class RunbookTest(unittest.TestCase):
    PATH = REPO / "docs" / "runbooks" / "prod-bootstrap.md"

    def setUp(self):
        self.assertTrue(self.PATH.is_file(), "docs/runbooks/prod-bootstrap.md is missing")
        self.text = self.PATH.read_text(encoding="utf-8")
        self.blocks = re.findall(r"(?ms)^ *```bash\n(.*?)^ *```", self.text)
        self.commands = "\n".join(self.blocks)

    def test_steps_are_in_dependency_order(self):
        steps = [
            "platform/network/cilium/files/gateway-api.sha256",
            "helm upgrade --install cilium platform/network/cilium",
            "create secret generic openbao-unseal",
            "create secret generic acme-dns-token",
            "ai-platform/gateway-access=true",
            "helm upgrade --install argocd platform/delivery/argocd",
            "kubectl apply -f clusters/prod/root.yaml",
        ]
        positions = [self.commands.find(step) for step in steps]
        self.assertNotIn(-1, positions, dict(zip(steps, positions)))
        self.assertEqual(positions, sorted(positions))

    def test_install_commands_use_prod_values(self):
        for release in ("cilium", "argocd"):
            line = next(x for x in self.commands.replace("\\\n", " ").splitlines() if f"--install {release} " in x)
            chart = re.search(r"--install \S+ (\S+)", line).group(1)
            self.assertIn(f"-f {chart}/values-prod.yaml", line)

    def test_paths_and_links_exist(self):
        for path in re.findall(r"(?<![\w/.-])(?:platform|clusters|talos|infra)/[\w./-]*\w", self.commands):
            self.assertTrue((REPO / path).exists(), path)
        for link in re.findall(r"\]\((?!https?:|#)([^)#]+)", self.text):
            self.assertTrue((self.PATH.parent / link).exists(), link)

    def test_blocks_are_valid_shell(self):
        for block in self.blocks:
            subprocess.run(["bash", "-n"], input=block, text=True, check=True)


if __name__ == "__main__":
    unittest.main()
