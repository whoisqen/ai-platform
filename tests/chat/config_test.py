#!/usr/bin/env python3
"""LibreChat and MongoDB (007 T006, T008, T020): offline render, limits, token passing and policies."""

import json
import pathlib
import re
import subprocess
import tempfile
import unittest

import yaml

REPO = pathlib.Path(__file__).resolve().parents[2]
APP = REPO / "apps" / "librechat"
CHART = APP / "chart"
POLICIES = [
    "policies/images/public-images.yaml",
    "policies/pods/disallow-privileges.yaml",
    "policies/pods/require-limits.yaml",
    "policies/pods/require-non-root.yaml",
    "policies/secrets/secrets-in-env.yaml",
    "policies/secrets/secrets-in-configmaps.yaml",
]
# The same order as in an Argo CD Application: the profile comes last.
VALUES = [APP / "config.yaml", APP / "assistants.yaml"]
TOOL_SERVERS = {"search_docs": "search", "calculate": "calc"}
# 008 T019: LibreChat's own Langfuse rating export, off unless this file is added.
FEEDBACK = APP / "feedback" / "values.yaml"
LANGFUSE_URL = "http://langfuse-web.langfuse.svc.cluster.local:3000"


def render(*profile, extra=()):
    files = [arg for f in [*VALUES, *profile] for arg in ("--values", str(f))]
    result = subprocess.run(
        ["helm", "template", "librechat", str(CHART), "--namespace", "librechat", *files, *extra],
        capture_output=True, encoding="utf-8", check=False,
    )
    if result.returncode:
        raise AssertionError(result.stderr)
    return [doc for doc in yaml.safe_load_all(result.stdout) if doc]


def find(docs, kind, name):
    (doc,) = [d for d in docs if d["kind"] == kind and d["metadata"]["name"] == name]
    return doc


def config(docs):
    return yaml.safe_load(find(docs, "ConfigMap", "librechat")["data"]["librechat.yaml"])


def container(docs, kind, name):
    (only,) = find(docs, kind, name)["spec"]["template"]["spec"]["containers"]
    return only


def langfuse_env(docs):
    return {e["name"]: e for e in container(docs, "Deployment", "librechat")["env"] if e["name"].startswith("LANGFUSE_")}


def egress_to_namespace(docs, namespace):
    rules = find(docs, "NetworkPolicy", "librechat")["spec"]["egress"]
    selector = {"matchLabels": {"kubernetes.io/metadata.name": namespace}}
    return [r for r in rules if any(t.get("namespaceSelector") == selector for t in r["to"])]


def assert_policies_accept(test, docs):
    with tempfile.NamedTemporaryFile("w", suffix=".yaml") as objects:
        yaml.safe_dump_all(docs, objects)
        objects.flush()
        for policy in POLICIES:
            result = subprocess.run(
                ["kyverno", "apply", str(REPO / policy), "--resource", objects.name],
                capture_output=True, encoding="utf-8", check=False,
            )
            test.assertEqual(result.returncode, 0, f"{policy}: {result.stdout}")
            test.assertRegex(result.stdout, r"pass: [1-9]\d*, fail: 0, warn: 0, error: 0", policy)


class AssistantTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.config = config(render())
        cls.specs = {s["name"]: s for s in cls.config["modelSpecs"]["list"]}

    def test_each_department_assistant_is_a_model_spec(self):
        folders = [p for p in (REPO / "assistants").iterdir() if (p / "assistant.json").is_file()]
        self.assertEqual(sorted(self.specs), sorted(p.name for p in folders))
        for folder in folders:
            described = json.loads((folder / "assistant.json").read_text(encoding="utf-8"))
            spec = self.specs[folder.name]
            self.assertEqual(spec["label"], described["title"])
            self.assertEqual(spec["preset"]["model"], described["model"])
            self.assertEqual(spec["preset"]["promptPrefix"], (folder / "instructions.md").read_text(encoding="utf-8"))
            self.assertEqual(spec["conversation_starters"], described["examples"])
            self.assertEqual(spec["mcpServers"], [TOOL_SERVERS[t] for t in described["tools"]])

    def test_users_cannot_pick_a_model(self):
        self.assertIs(self.config["modelSpecs"]["enforce"], True)
        self.assertIs(self.config["interface"]["modelSelect"], False)

    def test_generated_file_is_up_to_date(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = pathlib.Path(tmp) / "assistants.yaml"
            subprocess.run(["python3", "-B", str(APP / "render_assistants.py"), str(out)], check=True)
            self.assertEqual(out.read_text(encoding="utf-8"), (APP / "assistants.yaml").read_text(encoding="utf-8"))


class LimitsTest(unittest.TestCase):
    """specs/007-assistants-knowledge/contracts/file-limits.md, the part LibreChat can enforce."""

    @classmethod
    def setUpClass(cls):
        cls.config = config(render())

    def test_file_count_and_sizes(self):
        files = self.config["fileConfig"]
        self.assertEqual(files["serverFileSizeLimit"], 100)
        for endpoint in ("Platform", "agents", "default"):
            limits = files["endpoints"][endpoint]
            self.assertEqual((limits["fileLimit"], limits["fileSizeLimit"], limits["totalSizeLimit"]), (10, 100, 128))

    def test_archives_and_executables_are_refused(self):
        patterns = [re.compile(p) for p in self.config["fileConfig"]["endpoints"]["default"]["supportedMimeTypes"]]
        accepted = [
            "text/plain", "text/csv", "application/pdf", "image/png", "audio/mpeg", "video/mp4",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        ]
        refused = [
            "application/zip", "application/gzip", "application/x-tar", "application/x-7z-compressed",
            "application/vnd.rar", "application/x-msdownload", "application/x-executable",
            "application/x-sharedlib", "application/octet-stream", "application/java-archive", "text/x-shellscript",
        ]
        for mime in accepted:
            self.assertTrue(any(p.search(mime) for p in patterns), mime)
        for mime in refused:
            self.assertFalse(any(p.search(mime) for p in patterns), mime)

    def test_text_limit_and_history_compression(self):
        for spec in self.config["modelSpecs"]["list"]:
            self.assertEqual(spec["preset"]["maxContextTokens"], 200000)
        self.assertIs(self.config["summarization"]["enabled"], True)
        self.assertEqual(self.config["summarization"]["trigger"]["type"], "token_ratio")

    def test_local_context_fits_the_local_model(self):
        dockerfile = (REPO / "images/local-model/Dockerfile").read_text(encoding="utf-8")
        window = int(re.search(r'"--ctx-size",\s*"(\d+)"', dockerfile).group(1))
        for spec in config(render(CHART / "values-local.yaml"))["modelSpecs"]["list"]:
            self.assertLess(spec["preset"]["maxContextTokens"], window)


class TokenTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.docs = render()
        cls.config = config(cls.docs)
        cls.env = {e["name"]: e for e in container(cls.docs, "Deployment", "librechat")["env"]}

    def test_employee_token_goes_to_every_mcp_server(self):
        servers = self.config["mcpServers"]
        self.assertEqual(sorted(servers), ["calc", "search"])
        allowed = self.config["mcpSettings"]["allowedAddresses"]
        for name, server in servers.items():
            self.assertEqual(server["type"], "streamable-http")
            self.assertEqual(server["headers"]["Authorization"], "Bearer {{LIBRECHAT_OPENID_ACCESS_TOKEN}}")
            self.assertLessEqual(set(server["headers"]), {"Authorization", "x-conversation-id"})
            self.assertIs(server["startup"], False)
            self.assertEqual(server["url"], f"http://mcp-{name}.mcp.svc:8080")
            self.assertIn(f"mcp-{name}.mcp.svc:8080", allowed)

    def test_login_is_keycloak_only_with_token_reuse(self):
        want = {
            "OPENID_REUSE_TOKENS": "true", "OPENID_USE_PKCE": "true", "OPENID_CLIENT_ID": "chat",
            "ALLOW_EMAIL_LOGIN": "false", "ALLOW_REGISTRATION": "false", "ALLOW_PASSWORD_RESET": "false",
            "ALLOW_SOCIAL_LOGIN": "true", "SESSION_EXPIRY": "900000", "ALLOW_SHARED_LINKS": "false",
            "DEBUG_LOGGING": "false", "DEBUG_CONSOLE": "false",
        }
        self.assertEqual({k: self.env[k]["value"] for k in want}, want)

    def test_only_the_groups_of_the_chat_client_log_in(self):
        access = json.loads((REPO / "infra/modules/keycloak/access.json").read_text(encoding="utf-8"))
        self.assertEqual(self.env["OPENID_REQUIRED_ROLE"]["value"].split(","), access["services"]["chat"])
        self.assertEqual(self.env["OPENID_REQUIRED_ROLE_PARAMETER_PATH"]["value"], "groups")
        self.assertEqual(self.env["OPENID_REQUIRED_ROLE_TOKEN_KIND"]["value"], "access")

    def test_issuer_egress_is_closed_until_addresses_are_given(self):
        def blocks(docs):
            rules = find(docs, "NetworkPolicy", "librechat")["spec"]["egress"]
            return [(t["ipBlock"]["cidr"], r["ports"][0]["port"]) for r in rules for t in r["to"] if "ipBlock" in t]

        self.assertEqual(blocks(self.docs), [])
        with tempfile.NamedTemporaryFile("w", suffix=".yaml") as profile:
            profile.write("issuerEgress: {cidrs: [192.0.2.10/32]}\n")
            profile.flush()
            self.assertEqual(blocks(render(pathlib.Path(profile.name))), [("192.0.2.10/32", 443)])

    def test_secrets_only_by_reference(self):
        for name in ("CREDS_KEY", "CREDS_IV", "JWT_SECRET", "JWT_REFRESH_SECRET", "OPENID_SESSION_SECRET",
                     "OPENID_CLIENT_SECRET", "MONGO_URI", "GATEWAY_API_KEY"):
            self.assertIn("secretKeyRef", self.env[name]["valueFrom"], name)
        self.assertNotIn("Secret", [d["kind"] for d in self.docs])


class ConversationTest(unittest.TestCase):
    """008 T010: the canary picks a version by this header; needs no helm."""

    HEADER = {"x-conversation-id": "{{LIBRECHAT_BODY_CONVERSATIONID}}"}

    def setUp(self):
        self.config = yaml.safe_load((APP / "config.yaml").read_text(encoding="utf-8"))["librechat"]

    def test_the_gateway_gets_the_conversation_id(self):
        (endpoint,) = self.config["endpoints"]["custom"]
        self.assertEqual(endpoint.get("headers"), self.HEADER)

    def test_the_search_server_gets_the_conversation_id(self):
        headers = self.config["mcpServers"]["search"]["headers"]
        self.assertEqual({k: v for k, v in headers.items() if k != "Authorization"}, self.HEADER)


class FeedbackSettingsTest(unittest.TestCase):
    """008 T019: the values files themselves; needs no helm."""

    def test_disabled_in_the_chart_defaults(self):
        values = yaml.safe_load((CHART / "values.yaml").read_text(encoding="utf-8"))
        self.assertEqual(values.get("feedback"), {"enabled": False})

    def test_the_enabling_file_names_the_cluster_address_and_a_secret(self):
        values = yaml.safe_load(FEEDBACK.read_text(encoding="utf-8"))
        self.assertEqual(values, {"feedback": {
            "enabled": True, "baseUrl": LANGFUSE_URL, "secretName": "librechat-langfuse",
        }})


class FeedbackRenderTest(unittest.TestCase):
    """008 T019: the rendered chart with the rating export off and on."""

    @classmethod
    def setUpClass(cls):
        cls.default = render()
        cls.enabled = render(FEEDBACK)

    def test_disabled_by_default(self):
        for docs in (self.default, render(CHART / "values-local.yaml")):
            self.assertEqual(langfuse_env(docs), {})
            self.assertEqual(egress_to_namespace(docs, "langfuse"), [])

    def test_keys_come_from_a_secret_and_the_address_is_in_the_cluster(self):
        env = langfuse_env(self.enabled)
        self.assertEqual(sorted(env), ["LANGFUSE_BASE_URL", "LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY"])
        self.assertEqual(env["LANGFUSE_BASE_URL"]["value"], LANGFUSE_URL)
        for name, key in (("LANGFUSE_PUBLIC_KEY", "public-key"), ("LANGFUSE_SECRET_KEY", "secret-key")):
            self.assertEqual(env[name]["valueFrom"], {"secretKeyRef": {"name": "librechat-langfuse", "key": key}})
            self.assertNotIn("value", env[name])
        self.assertNotIn("Secret", [d["kind"] for d in self.enabled])

    def test_one_egress_rule_to_langfuse(self):
        self.assertEqual(egress_to_namespace(self.enabled, "langfuse"), [{
            "to": [{"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "langfuse"}}}],
            "ports": [{"protocol": "TCP", "port": 3000}],
        }])

    def test_the_issuer_rule_is_still_appended(self):
        with tempfile.NamedTemporaryFile("w", suffix=".yaml") as profile:
            profile.write("issuerEgress: {cidrs: [192.0.2.10/32]}\n")
            profile.flush()
            docs = render(FEEDBACK, pathlib.Path(profile.name))
        rules = find(docs, "NetworkPolicy", "librechat")["spec"]["egress"]
        self.assertEqual([t["ipBlock"]["cidr"] for r in rules for t in r["to"] if "ipBlock" in t], ["192.0.2.10/32"])
        self.assertEqual(len(egress_to_namespace(docs, "langfuse")), 1)

    def test_the_cloud_default_is_never_used(self):
        # LibreChat falls back to the public cloud without a base URL, so the render must fail.
        for extra in (["--set", "feedback.enabled=true"],
                      ["--values", str(FEEDBACK), "--set", "feedback.baseUrl="]):
            with self.assertRaisesRegex(AssertionError, "feedback"):
                render(extra=extra)

    def test_policies_accept_every_object(self):
        assert_policies_accept(self, self.enabled)


class PodTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.docs = render()

    def test_policies_accept_every_object(self):
        assert_policies_accept(self, self.docs)

    def test_read_only_roots_without_tokens(self):
        for kind, name in (("Deployment", "librechat"), ("StatefulSet", "librechat-mongodb")):
            pod = find(self.docs, kind, name)["spec"]["template"]["spec"]
            self.assertIs(pod["automountServiceAccountToken"], False)
            self.assertIs(container(self.docs, kind, name)["securityContext"]["readOnlyRootFilesystem"], True)

    def test_mongodb_requires_authentication_and_keeps_data(self):
        env = {e["name"]: e for e in container(self.docs, "StatefulSet", "librechat-mongodb")["env"]}
        for name in ("MONGO_INITDB_ROOT_USERNAME", "MONGO_INITDB_ROOT_PASSWORD"):
            self.assertIn("secretKeyRef", env[name]["valueFrom"])
        self.assertTrue(find(self.docs, "StatefulSet", "librechat-mongodb")["spec"]["volumeClaimTemplates"])

    def test_network_is_default_deny(self):
        for name in ("librechat", "librechat-mongodb"):
            spec = find(self.docs, "NetworkPolicy", name)["spec"]
            self.assertEqual(spec["policyTypes"], ["Ingress", "Egress"])
        database = find(self.docs, "NetworkPolicy", "librechat-mongodb")["spec"]
        self.assertEqual(database["egress"], [])
        (rule,) = database["ingress"]
        clients = [p["podSelector"]["matchLabels"]["app.kubernetes.io/name"] for p in rule["from"]]
        self.assertEqual(clients, ["librechat", "mongodb-backup"])
        for rule in find(self.docs, "NetworkPolicy", "librechat")["spec"]["egress"]:
            self.assertTrue(rule.get("to"), f"egress to anywhere: {rule}")


class LocalProfileTest(unittest.TestCase):
    """The local demo: HTTPS login through the platform gateway with small limits."""

    @classmethod
    def setUpClass(cls):
        cls.docs = render(CHART / "values-local.yaml")
        cls.env = {e["name"]: e for e in container(cls.docs, "Deployment", "librechat")["env"]}

    def test_https_addresses(self):
        self.assertEqual(self.env["DOMAIN_CLIENT"]["value"], "https://assistant.localhost:8443")
        self.assertEqual(self.env["OPENID_ISSUER"]["value"], "https://keycloak.localhost:8443/realms/platform")

    def test_route_and_gateway_network(self):
        route = find(self.docs, "HTTPRoute", "librechat")
        self.assertEqual(route["spec"]["hostnames"], ["assistant.localhost"])
        policy = find(self.docs, "CiliumNetworkPolicy", "librechat-gateway")["spec"]
        self.assertEqual(policy["ingress"][0]["fromEntities"], ["ingress"])
        self.assertEqual(policy["egress"][0]["toEntities"], ["ingress"])
        self.assertEqual(policy["egress"][0]["toPorts"][0]["ports"], [{"port": "8443", "protocol": "TCP"}])

    def test_the_local_ca_is_trusted(self):
        self.assertEqual(self.env["NODE_EXTRA_CA_CERTS"]["value"], "/app/ca/ca.crt")
        volumes = find(self.docs, "Deployment", "librechat")["spec"]["template"]["spec"]["volumes"]
        self.assertIn({"name": "ca", "configMap": {"name": "local-ca"}}, volumes)

    def test_small_memory(self):
        app = container(self.docs, "Deployment", "librechat")["resources"]
        database = container(self.docs, "StatefulSet", "librechat-mongodb")
        self.assertEqual((app["requests"]["memory"], app["limits"]["memory"]), ("384Mi", "1Gi"))
        self.assertEqual(database["resources"]["limits"]["memory"], "512Mi")
        self.assertIn("--wiredTigerCacheSizeGB=0.25", database["args"])

    def test_no_route_or_ca_without_the_local_values(self):
        docs = render()
        self.assertFalse([d for d in docs if d["kind"] in ("HTTPRoute", "CiliumNetworkPolicy")])
        self.assertNotIn("NODE_EXTRA_CA_CERTS", [e["name"] for e in container(docs, "Deployment", "librechat")["env"]])

    def test_policies_accept_every_object(self):
        assert_policies_accept(self, self.docs)

    def test_application_renders_the_same_files(self):
        app = yaml.safe_load((REPO / "clusters/local/apps/librechat.yaml").read_text(encoding="utf-8"))
        self.assertEqual(app["spec"]["source"]["path"], "apps/librechat/chart")
        self.assertEqual(app["spec"]["source"]["helm"]["valueFiles"],
                         ["values.yaml", "../config.yaml", "../assistants.yaml", "values-local.yaml"])

    def test_the_model_gateway_admits_the_chat(self):
        policy = find(self.docs, "NetworkPolicy", "envoy-models-chat")
        self.assertEqual(policy["metadata"]["namespace"], "envoy-gateway-system")
        self.assertEqual(policy["spec"]["podSelector"]["matchLabels"], {"gateway.envoyproxy.io/owning-gateway-name": "models"})
        (rule,) = policy["spec"]["ingress"]
        self.assertEqual(rule["from"], [{"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "librechat"}},
                                         "podSelector": {"matchLabels": {"app.kubernetes.io/name": "librechat"}}}])
        self.assertEqual(rule["ports"], [{"protocol": "TCP", "port": 8080}])
        self.assertNotIn("envoy-models-chat", [d["metadata"]["name"] for d in render()])


class ProdProfileTest(unittest.TestCase):
    """Prod form: placeholder names, secrets from OpenBao (docs/secrets.md) and the prod gateway port."""

    SECRETS = {
        "librechat": ("librechat/librechat", ["creds-key", "creds-iv", "jwt-secret", "jwt-refresh-secret",
                                              "session-secret", "oidc-client-secret", "mongo-uri", "gateway-api-key"]),
        "librechat-mongodb": ("librechat/librechat-mongodb", ["username", "password"]),
    }

    @classmethod
    def setUpClass(cls):
        cls.docs = render(CHART / "values-prod.yaml")
        cls.env = {e["name"]: e for e in container(cls.docs, "Deployment", "librechat")["env"]}

    def test_addresses_are_obvious_placeholders_over_https(self):
        self.assertEqual(self.env["DOMAIN_CLIENT"]["value"], "https://chat.example.test")
        self.assertEqual(self.env["OPENID_ISSUER"]["value"], "https://sso.example.test/realms/platform")
        self.assertEqual(find(self.docs, "HTTPRoute", "librechat")["spec"]["hostnames"], ["chat.example.test"])
        self.assertNotIn(".localhost", yaml.safe_dump_all(self.docs))

    def test_the_issuer_is_reached_through_the_prod_gateway_port(self):
        egress = find(self.docs, "CiliumNetworkPolicy", "librechat-gateway")["spec"]["egress"]
        self.assertEqual(egress[0]["toPorts"][0]["ports"], [{"port": "443", "protocol": "TCP"}])

    def test_every_secret_reference_is_filled_from_openbao(self):
        externals = {d["spec"]["target"]["name"]: d for d in self.docs if d["kind"] == "ExternalSecret"}
        self.assertEqual(sorted(externals), sorted(self.SECRETS))
        for name, (path, keys) in self.SECRETS.items():
            spec = externals[name]["spec"]
            self.assertEqual(spec["secretStoreRef"], {"kind": "SecretStore", "name": "openbao"})
            self.assertEqual(spec["refreshInterval"], "1m")
            self.assertEqual(spec["data"], [{"secretKey": k, "remoteRef": {"key": path, "property": k}} for k in keys])
        used = set()
        for kind, name in (("Deployment", "librechat"), ("StatefulSet", "librechat-mongodb")):
            used |= {(e["valueFrom"]["secretKeyRef"]["name"], e["valueFrom"]["secretKeyRef"]["key"])
                     for e in container(self.docs, kind, name)["env"] if "valueFrom" in e}
        self.assertEqual(used, {(name, key) for name, (_, keys) in self.SECRETS.items() for key in keys})

    def test_no_external_secrets_outside_prod(self):
        for docs in (render(), render(CHART / "values-local.yaml")):
            self.assertNotIn("ExternalSecret", [d["kind"] for d in docs])

    def test_images_are_pinned_by_digest(self):
        for kind, name in (("Deployment", "librechat"), ("StatefulSet", "librechat-mongodb")):
            self.assertRegex(container(self.docs, kind, name)["image"], r"@sha256:[0-9a-f]{64}$")

    def test_the_model_gateway_admits_the_chat(self):
        find(self.docs, "NetworkPolicy", "envoy-models-chat")

    def test_policies_accept_every_object(self):
        assert_policies_accept(self, self.docs)


class BackupTest(unittest.TestCase):
    """MongoDB copies follow the tiers of 004 T020."""

    @classmethod
    def setUpClass(cls):
        chart = str(REPO / "platform/data/backup")
        out = subprocess.run(
            ["helm", "template", "backup", chart, "--namespace", "backup", "--set", "mongodb.enabled=true"],
            capture_output=True, encoding="utf-8", check=True,
        ).stdout
        cls.docs = [d for d in yaml.safe_load_all(out) if d]

    def jobs(self):
        return [d for d in self.docs if d["kind"] == "CronJob" and d["metadata"]["name"].startswith("mongodb-backup")]

    def test_three_tiers_under_the_retention_prefixes(self):
        got = {}
        for job in self.jobs():
            pod = job["spec"]["jobTemplate"]["spec"]["template"]["spec"]
            env = {e["name"]: e.get("value") for e in pod["containers"][0]["env"]}
            got[job["metadata"]["name"]] = (job["spec"]["schedule"], env["PREFIX"])
        self.assertEqual(got, {
            "mongodb-backup": ("0 */6 * * *", "6h/mongodb"),
            "mongodb-backup-daily": ("30 1 * * *", "daily/mongodb"),
            "mongodb-backup-weekly": ("30 2 * * 0", "weekly/mongodb"),
        })

    def test_same_database_image_as_the_server(self):
        server = container(render(), "StatefulSet", "librechat-mongodb")["image"]
        for job in self.jobs():
            (dump,) = job["spec"]["jobTemplate"]["spec"]["template"]["spec"]["initContainers"]
            self.assertEqual(dump["image"], server)

    def test_off_by_default(self):
        out = subprocess.run(["helm", "template", "backup", str(REPO / "platform/data/backup")],
                             capture_output=True, encoding="utf-8", check=True).stdout
        self.assertNotIn("mongodb", out)


if __name__ == "__main__":
    unittest.main()
