#!/usr/bin/env python3
"""Prod secrets of Qdrant, Neo4j and the model workflows, and the Argo Workflows chart; no cluster needed."""

import hashlib
import json
import pathlib
import re
import shutil
import subprocess
import tempfile
import unittest
import urllib.parse
import urllib.request

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
AUTOMATION = ROOT / "platform" / "automation"
ARGO = AUTOMATION / "argo-workflows"
ARCHIVE = ("argo-workflows-2.0.23.tgz",
           "https://github.com/argoproj/argo-helm/releases/download/argo-workflows-2.0.23/argo-workflows-2.0.23.tgz",
           "1298c830d7dcaddbbb0637c8206a92eff7d0378700e09914872f012ef59cb64a")
IMAGE = re.compile(r"quay\.io/argoproj/(workflow-controller|argocli|argoexec):v4\.1\.8@sha256:[0-9a-f]{64}")


def run(args):
    result = subprocess.run(args, capture_output=True, text=True, check=False)
    if result.returncode:
        raise AssertionError(result.stdout + result.stderr)
    return result.stdout


def load(text):
    return [doc for doc in yaml.safe_load_all(text) if doc]


def kind(docs, name):
    return [doc for doc in docs if doc["kind"] == name]


def named(docs, what, name):
    (found,) = [doc for doc in kind(docs, what) if doc["metadata"]["name"] == name]
    return found


def remote(secret):
    return {item["secretKey"]: (item["remoteRef"]["key"], item["remoteRef"]["property"]) for item in secret["spec"].get("data", [])}


def apply_policies(test, resources):
    rules = [ROOT / "policies" / "images" / "public-images.yaml", *sorted((ROOT / "policies" / "pods").glob("*.yaml"))]
    with tempfile.TemporaryDirectory() as work:
        path = pathlib.Path(work) / "resources.yaml"
        path.write_text(yaml.safe_dump_all(resources), encoding="utf-8")
        for rule in rules:
            result = subprocess.run(["kyverno", "apply", str(rule), "--resource", str(path)], capture_output=True, text=True)
            output = result.stdout + result.stderr
            test.assertEqual(result.returncode, 0, output)
            test.assertRegex(output, r"pass: [1-9]\d*, fail: 0, warn: 0, error: 0", rule.name)


class StoreAssertions(unittest.TestCase):
    def assert_from_openbao(self, secret, namespace):
        self.assertEqual(secret["spec"]["secretStoreRef"], {"kind": "SecretStore", "name": "openbao"})
        self.assertEqual(secret["metadata"].get("namespace", namespace), namespace)
        self.assertEqual(secret["spec"]["target"]["name"], secret["metadata"]["name"])
        self.assertIn("SkipDryRunOnMissingResource=true", secret["metadata"]["annotations"]["argocd.argoproj.io/sync-options"])


class DataSecretsTest(StoreAssertions):
    def render(self, name, *values):
        """Renders the chart's own templates; dependencies are left out, so nothing is downloaded."""
        with tempfile.TemporaryDirectory() as work:
            chart = pathlib.Path(work) / name
            shutil.copytree(ROOT / "platform" / "data" / name, chart, ignore=shutil.ignore_patterns("charts", "Chart.lock"))
            meta = yaml.safe_load((chart / "Chart.yaml").read_text(encoding="utf-8"))
            meta.pop("dependencies", None)
            (chart / "Chart.yaml").write_text(yaml.safe_dump(meta), encoding="utf-8")
            args = ["helm", "template", name, str(chart), "--namespace", name]
            for file in values:
                args += ["--values", str(chart / file)]
            return load(run(args))

    def check(self, name, secret_name, keys):
        self.assertEqual(kind(self.render(name, "values.yaml"), "ExternalSecret"), [], "only prod reads the store")
        secret = named(self.render(name, "values.yaml", "values-prod.yaml"), "ExternalSecret", secret_name)
        self.assert_from_openbao(secret, name)
        self.assertEqual(remote(secret), {key: (f"{name}/{secret_name}", key) for key in keys})

    def test_qdrant_keys_come_from_openbao(self):
        self.check("qdrant", "qdrant-api-keys", ("api-key", "read-only-api-key"))

    def test_neo4j_password_comes_from_openbao(self):
        self.check("neo4j", "neo4j-auth", ("auth",))


class ModelWorkflowSecretsTest(StoreAssertions):
    def secrets(self, directory):
        return load((AUTOMATION / directory / "templates" / "external-secrets.yaml").read_text(encoding="utf-8"))

    def test_github_tokens(self):
        for namespace in ("model-tests", "model-release"):
            with self.subTest(namespace):
                secret = named(self.secrets(namespace), "ExternalSecret", "model-release-github")
                self.assert_from_openbao(secret, namespace)
                self.assertEqual(secret["metadata"]["namespace"], namespace)
                self.assertEqual(remote(secret), {"token": (f"{namespace}/model-release-github", "token")})

    def test_test_job_settings_have_a_producer(self):
        secret = named(self.secrets("model-tests"), "ExternalSecret", "model-tests-assistant")
        self.assert_from_openbao(secret, "model-tests")
        # Role tokens are entered in OpenBao; the in-cluster addresses are not secret and stay in Git.
        self.assertEqual(secret["spec"]["dataFrom"], [{"extract": {"key": "model-tests/model-tests-assistant"}}])
        template = secret["spec"]["target"]["template"]
        self.assertEqual(template["mergePolicy"], "Merge")
        self.assertEqual(template["data"], {"GATEWAY_URL": "http://models.envoy-gateway-system.svc:8080",
                                            "SEARCH_URL": "http://mcp-search.mcp.svc:8080"})

    def test_addresses_are_open_in_the_network_policies(self):
        secret = named(self.secrets("model-tests"), "ExternalSecret", "model-tests-assistant")
        urls = secret["spec"]["target"]["template"]["data"]
        policies = load((AUTOMATION / "model-tests" / "network-policy.yaml").read_text(encoding="utf-8"))
        egress = named(policies, "NetworkPolicy", "model-tests")["spec"]["egress"]
        reachable = {(peer["namespaceSelector"]["matchLabels"]["kubernetes.io/metadata.name"], port["port"])
                     for rule in egress for peer in rule["to"] if "namespaceSelector" in peer for port in rule["ports"]}
        for name, url in urls.items():
            with self.subTest(name):
                parsed = urllib.parse.urlparse(url)
                self.assertIn((parsed.hostname.split(".")[1], parsed.port), reachable)
        search = load((ROOT / "apps" / "mcp-servers" / "network-policy.yaml").read_text(encoding="utf-8"))
        peers = [peer["namespaceSelector"]["matchLabels"].get("kubernetes.io/metadata.name")
                 for rule in named(search, "NetworkPolicy", "mcp-search")["spec"]["ingress"] for peer in rule["from"]
                 if "namespaceSelector" in peer]
        self.assertIn("model-tests", peers)


class ArgoWorkflowsTest(StoreAssertions):
    @classmethod
    def setUpClass(cls):
        work = tempfile.TemporaryDirectory()
        cls.addClassCleanup(work.cleanup)
        chart = pathlib.Path(work.name) / "chart"
        shutil.copytree(ARGO, chart, ignore=shutil.ignore_patterns("charts"))
        name, url, digest = ARCHIVE
        with urllib.request.urlopen(url, timeout=60) as response:
            data = response.read()
        if hashlib.sha256(data).hexdigest() != digest:
            raise AssertionError(f"{name}: the chart archive changed")
        (chart / "charts").mkdir()
        (chart / "charts" / name).write_bytes(data)
        base = ["helm", "template", "argo-workflows", str(chart), "--namespace", "night-shift", "--include-crds",
                "--values", str(chart / "values.yaml")]
        cls.base = load(run(base))
        cls.prod = load(run(base + ["--values", str(chart / "values-prod.yaml")]))
        cls.config = yaml.safe_load(named(cls.prod, "ConfigMap", "argo-workflows-workflow-controller-configmap")["data"]["config"])

    def container(self, deployment):
        (found,) = named(self.prod, "Deployment", deployment)["spec"]["template"]["spec"]["containers"]
        return found

    def executor_image(self):
        args = self.container("argo-workflows-workflow-controller")["args"]
        return args[args.index("--executor-image") + 1]

    def test_only_controller_and_server_run_from_pinned_images(self):
        self.assertEqual(sorted(d["metadata"]["name"] for d in kind(self.prod, "Deployment")),
                         ["argo-workflows-server", "argo-workflows-workflow-controller"])
        self.assertEqual(kind(self.prod, "Job") + kind(self.prod, "StatefulSet") + kind(self.prod, "DaemonSet"), [])
        images = [self.container(d["metadata"]["name"])["image"] for d in kind(self.prod, "Deployment")]
        for image in images + [self.executor_image()]:
            self.assertRegex(image, IMAGE)
            self.assertTrue(IMAGE.fullmatch(image), image)

    def test_no_rights_beyond_the_two_services(self):
        self.assertEqual([d["metadata"]["name"] for d in kind(self.prod, "ClusterRole")], ["argo-workflows-workflow-controller"])
        self.assertEqual([d["metadata"]["name"] for d in kind(self.prod, "Role")], ["argo-workflows-server"])

    def test_crds_are_rendered(self):
        names = {d["metadata"]["name"] for d in kind(self.prod, "CustomResourceDefinition")}
        self.assertLessEqual({"workflows.argoproj.io", "workflowtemplates.argoproj.io", "cronworkflows.argoproj.io"}, names)

    def test_pods_pass_the_cluster_policies(self):
        pods = []
        for deployment in kind(self.prod, "Deployment"):
            template = deployment["spec"]["template"]
            pods.append({"apiVersion": "v1", "kind": "Pod", "metadata": {"name": deployment["metadata"]["name"]},
                         "spec": template["spec"]})
        # What the controller adds to every workflow pod, next to the plan step of the night shift.
        executor = self.config["executor"]
        injected = {"image": self.executor_image(), "resources": executor["resources"],
                    "securityContext": executor["securityContext"]}
        form = load((AUTOMATION / "night-shift" / "template.yaml").read_text(encoding="utf-8"))
        (workflow,) = kind(form, "WorkflowTemplate")
        (plan,) = [t for t in workflow["spec"]["templates"] if "script" in t]
        script = {k: v for k, v in plan["script"].items() if k not in ("source", "env", "volumeMounts")}
        spec = {"initContainers": [{"name": "init", **injected}], "containers": [{"name": "main", **script}, {"name": "wait", **injected}]}
        context = plan.get("securityContext") or workflow["spec"].get("securityContext")
        if context:
            spec["securityContext"] = context
        pods.append({"apiVersion": "v1", "kind": "Pod", "metadata": {"name": "night-shift-plan"}, "spec": spec})
        apply_policies(self, pods)

    def test_network_policies_select_the_pods(self):
        for name in ("argo-workflows-server", "argo-workflows-workflow-controller"):
            labels = named(self.prod, "Deployment", name)["spec"]["template"]["metadata"]["labels"]
            policy = named(self.prod, "NetworkPolicy", name.replace("workflow-controller", "controller"))
            self.assertLessEqual(policy["spec"]["podSelector"]["matchLabels"].items(), labels.items())

    def test_controller_keeps_the_template_restriction(self):
        self.assertEqual(self.config["workflowRestrictions"], {"templateReferencing": "Strict"})
        self.assertNotIn("--namespaced", self.container("argo-workflows-workflow-controller")["args"])

    def test_server_is_sso_only_and_limited_to_its_namespace(self):
        args = self.container("argo-workflows-server")["args"]
        self.assertIn("--auth-mode=sso", args)
        self.assertEqual([a for a in args if a.startswith("--auth-mode=")], ["--auth-mode=sso"])
        self.assertIn("--namespaced", args)
        bound = [b for b in kind(self.prod, "ClusterRoleBinding") + kind(self.prod, "RoleBinding")
                 if any(s["name"] == "argo-workflows-server" for s in b["subjects"])]
        self.assertEqual([(b["kind"], b["metadata"]["namespace"]) for b in bound], [("RoleBinding", "night-shift")])
        role = named(self.prod, "Role", bound[0]["roleRef"]["name"])
        secrets = [(rule["verbs"], rule.get("resourceNames")) for rule in role["rules"] if "secrets" in rule["resources"]]
        self.assertIn((["get"], ["sso", "argo-sso", "night-shift-operator.service-account-token"]), secrets)
        self.assertEqual([verbs for verbs, names in secrets if not names], [["create"]])

    def test_login_matches_the_keycloak_client(self):
        sso = self.config["sso"]
        redirect = urllib.parse.urlparse(sso["redirectUrl"])
        self.assertEqual(sso["issuer"], "https://sso.example.test/realms/platform")
        tfvars = (ROOT / "infra" / "envs" / "prod" / "services" / "terraform.tfvars.example").read_text(encoding="utf-8")
        self.assertIn(f'["{sso["redirectUrl"]}"]', tfvars)
        route = named(self.prod, "HTTPRoute", "argo-workflows")["spec"]
        self.assertEqual(route["hostnames"], [redirect.hostname])
        self.assertEqual(route["rules"][0]["backendRefs"], [{"name": "argo-workflows-server", "port": 2746}])
        secret = named(self.prod, "ExternalSecret", "argo-sso")
        self.assert_from_openbao(secret, "night-shift")
        self.assertEqual(sso["clientId"], {"name": "argo-sso", "key": "client-id"})
        access = json.loads((ROOT / "infra" / "modules" / "keycloak" / "access.json").read_text(encoding="utf-8"))
        client = secret["spec"]["target"]["template"]["data"]["client-id"]
        self.assertEqual(client, "night-shift")
        self.assertIn(client, json.dumps(access))
        self.assertEqual(secret["spec"]["target"]["template"]["data"]["client-secret"], "{{ .clientSecret }}")
        self.assertEqual(remote(secret), {"clientSecret": ("night-shift/argo-sso", "client-secret")})

    def test_gateway_and_issuer_directions(self):
        ingress = named(self.prod, "CiliumNetworkPolicy", "argo-workflows-gateway")["spec"]
        self.assertEqual(ingress["ingress"], [{"fromEntities": ["ingress"],
                                              "toPorts": [{"ports": [{"port": "2746", "protocol": "TCP"}]}]}])
        # The public issuer is served by the gateway on the cluster nodes, which ipBlock cannot name.
        egress = named(self.prod, "CiliumNetworkPolicy", "argo-workflows-issuer")["spec"]
        self.assertEqual(egress["egress"], [{"toEntities": ["host", "remote-node"],
                                             "toPorts": [{"ports": [{"port": "443", "protocol": "TCP"}]}]}])
        for policy in (ingress, egress):
            self.assertEqual(policy["endpointSelector"]["matchLabels"], {"app.kubernetes.io/name": "argo-workflows-server"})

    def test_base_values_expose_nothing(self):
        for what in ("ExternalSecret", "HTTPRoute", "CiliumNetworkPolicy"):
            self.assertEqual(kind(self.base, what), [], what)


if __name__ == "__main__":
    unittest.main()
