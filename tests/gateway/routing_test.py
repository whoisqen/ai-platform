#!/usr/bin/env python3
"""Token and group check and department routes, without a cluster (005 T012, T013, T051)."""

import json
import http.client
import pathlib
import socket
import subprocess
import tempfile
import time
import unittest

import yaml

import render as gateway
import standalone

SHARED = ["developers", "product", "support", "sales", "marketing", "platform-admins"]
CLOSED = ["hr", "accounting", "management"]
ACCESS = {"code": ["developers"], "reasoning": ["developers"], "general": SHARED, "qwen-closed": CLOSED}


class AuthTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.docs = gateway.render()

    def policy(self):
        (policy,) = gateway.kind(self.docs, "SecurityPolicy")
        return policy["spec"]

    def test_policy_covers_the_whole_gateway(self):
        self.assertEqual(self.policy()["targetRefs"], [{"group": "gateway.networking.k8s.io", "kind": "Gateway", "name": "models"}])

    def test_token_is_required_and_bound_to_issuer_and_audience(self):
        jwt = self.policy()["jwt"]
        self.assertNotIn("optional", jwt)
        self.assertNotIn("failOpen", jwt)
        (provider,) = jwt["providers"]
        self.assertTrue(provider["issuer"].endswith("/realms/platform"))
        self.assertEqual(sorted(provider["audiences"]), ["agent-api", "chat"])
        self.assertTrue(provider["remoteJWKS"]["uri"].endswith("/realms/platform/protocol/openid-connect/certs"))
        for rule in self.policy()["authorization"]["rules"]:
            self.assertEqual(rule["principal"]["jwt"]["provider"], provider["name"])
            (claim,) = rule["principal"]["jwt"]["claims"]
            self.assertEqual((claim["name"], claim["valueType"]), ("groups", "StringArray"))

    def test_token_is_read_from_the_authorization_header_only(self):
        (provider,) = self.policy()["jwt"]["providers"]
        self.assertEqual(provider.get("extractFrom"), {"headers": [{"name": "Authorization", "valuePrefix": "Bearer "}]})

    def test_every_allow_rule_requires_an_expiry(self):
        required = "metadata.filter_metadata['envoy.filters.http.jwt_authn']['keycloak']['exp'] > 0.0"
        for rule in self.policy()["authorization"]["rules"]:
            self.assertEqual(rule.get("cel"), required if rule["action"] == "Allow" else None, rule["name"])

    def test_deny_by_default(self):
        self.assertEqual(self.policy()["authorization"]["defaultAction"], "Deny")
        for model in ["deepseek", "qwen-shared", "local-chat", "unknown", None]:
            for group in gateway.GROUPS:
                self.assertFalse(gateway.allowed(self.docs, {gateway.MODEL_HEADER: model}, [group]), (model, group))

    def test_access_matrix(self):
        for model, groups in ACCESS.items():
            for group in gateway.GROUPS:
                got = gateway.allowed(self.docs, {gateway.MODEL_HEADER: model}, [group])
                self.assertEqual(got, group in groups, (model, group))
            self.assertFalse(gateway.allowed(self.docs, {gateway.MODEL_HEADER: model}, []), model)

    def test_only_chat_completions_is_open(self):
        headers = {gateway.MODEL_HEADER: "code"}
        for path, method in [("/v1/completions", "POST"), ("/v1/responses", "POST"), ("/v1/messages", "POST"),
                             ("/tokenize", "POST"), (gateway.CHAT, "GET")]:
            self.assertFalse(gateway.allowed(self.docs, headers, ["developers"], path, method), (path, method))

    def test_closed_departments_get_no_union_of_rights(self):
        for groups in [["hr", "support"], ["management", "developers"], ["accounting", "platform-admins"]]:
            for model in ACCESS:
                got = gateway.allowed(self.docs, {gateway.MODEL_HEADER: model}, groups)
                self.assertEqual(got, model == "qwen-closed", (model, groups))

    def test_only_developers_reach_deepseek(self):
        for rule in gateway.rules(self.docs):
            headers = {h["name"]: h["value"] for h in rule["matches"][0]["headers"]}
            if "deepseek" not in [ref["name"] for ref in rule["backendRefs"]]:
                continue
            for group in gateway.GROUPS:
                self.assertEqual(gateway.allowed(self.docs, headers, [group]), group == "developers", (headers, group))

    def test_issuer_can_be_overridden_by_the_profile(self):
        docs = gateway.render("--set", "auth.issuer=https://sso.other.test/realms/platform")
        (policy,) = gateway.kind(docs, "SecurityPolicy")
        self.assertEqual(policy["spec"]["jwt"]["providers"][0]["issuer"], "https://sso.other.test/realms/platform")


class RouteTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.docs = gateway.render()

    def test_department_routes(self):
        for model, backend in {"code": "deepseek", "reasoning": "deepseek", "general": "qwen-shared", "qwen-closed": "qwen-closed"}.items():
            name, body = gateway.upstream(self.docs, model)
            self.assertEqual((name, body["model"]), (backend, backend), model)

    def test_physical_names_are_not_routed(self):
        for model in ["deepseek", "qwen-shared", "local-chat"]:
            self.assertIsNone(gateway.upstream(self.docs, model), model)

    def test_one_backend_per_server_and_one_egress_rule(self):
        for name in ["Backend", "AIServiceBackend"]:
            names = sorted(doc["metadata"]["name"] for doc in gateway.kind(self.docs, name))
            self.assertEqual(names, ["deepseek", "qwen-closed", "qwen-shared"], name)
        self.assertEqual(sorted(egress(self.docs)), [("keycloak", 8080), ("models/deepseek", 8000),
                                                    ("models/qwen-closed", 8000), ("models/qwen-shared", 8000)])

    def test_models_endpoint_lists_each_name_once(self):
        listed = [r["matches"][0]["headers"][0]["value"] for r in gateway.rules(self.docs) if not r.get("excludeFromModelsEndpoint")]
        self.assertEqual(sorted(listed), sorted(ACCESS))

    def test_route_without_allowed_groups_is_rejected(self):
        result = gateway.helm("--set", "departments.models[0].name=extra", "--set", "departments.models[0].backend=deepseek")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("auth.yaml", result.stderr)


class LocalTest(unittest.TestCase):
    """Without a token check the department routes must never be rendered."""

    def test_no_department_routes_without_auth(self):
        docs = gateway.local()
        self.assertFalse(gateway.kind(docs, "SecurityPolicy"))
        models = [r["matches"][0]["headers"][0]["value"] for r in gateway.rules(docs)]
        self.assertEqual(models, ["local-chat", "local-simulator"])
        self.assertNotIn("deepseek", [doc["metadata"]["name"] for doc in gateway.kind(docs, "Backend")])
        self.assertNotIn(("keycloak", 8080), egress(docs))


class RequestLimitsTest(unittest.TestCase):
    """005 T014: large requests and long answers, with and without the token check."""

    @classmethod
    def setUpClass(cls):
        cls.renders = [gateway.render(), gateway.local()]

    def client(self, docs):
        (policy,) = gateway.kind(docs, "ClientTrafficPolicy")
        return policy["spec"]

    def test_requests_up_to_200_mib_are_accepted(self):
        for docs in self.renders:
            self.assertEqual(self.client(docs)["connection"]["bufferLimit"], "200Mi")

    def test_long_answers_are_not_cut_off(self):
        for docs in self.renders:
            for rule in gateway.rules(docs):
                self.assertEqual(rule["timeouts"]["request"], "3600s")
            # An answer that is not streamed sends nothing while it is generated.
            self.assertEqual(self.client(docs)["timeout"]["http"]["streamIdleTimeout"], "3600s")
        external = [d for d in gateway.kind(self.renders[1], "HTTPRoute") if d["metadata"]["name"] == "models-external"]
        self.assertEqual(external[0]["spec"]["rules"][0]["timeouts"]["request"], "3600s")

    def test_buffering_containers_can_hold_the_largest_request(self):
        for docs in self.renders:
            (proxy,) = gateway.kind(docs, "EnvoyProxy")
            (config,) = gateway.kind(docs, "GatewayConfig")
            envoy = proxy["spec"]["provider"]["kubernetes"]["envoyDeployment"]["container"]["resources"]
            for resources in [envoy, config["spec"]["extProc"]["kubernetes"]["resources"]]:
                self.assertEqual(resources["limits"]["memory"], "1Gi")


class DirectAccessTest(unittest.TestCase):
    """Model servers accept requests from the gateway Envoy only; reads files, needs no helm (005 T010)."""

    ENVOY = {"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "envoy-gateway-system"}},
             "podSelector": {"matchLabels": {"gateway.envoyproxy.io/owning-gateway-name": "models"}}}

    def servers(self):
        """Local model server applications by catalog entry name."""
        found = {}
        for path in sorted((gateway.REPO / "clusters/local/apps").glob("*.yaml")):
            source = yaml.safe_load(path.read_text())["spec"].get("source", {})
            if source.get("path") == "serving/chart":
                entry = pathlib.PurePosixPath(source["helm"]["valueFiles"][-1]).stem
                found[entry] = source["helm"].get("valuesObject", {})
        return found

    def test_every_routed_local_model_has_a_server_application(self):
        routes = yaml.safe_load(gateway.ROUTES.read_text())["routes"]
        self.assertLessEqual({r["model"] for r in routes}, set(self.servers()))

    def test_only_the_gateway_may_call_a_local_model_server(self):
        servers = self.servers()
        self.assertTrue(servers)
        for name, values in servers.items():
            self.assertEqual(values.get("network", {}).get("ingressFrom"), [self.ENVOY], name)

    def test_chart_and_catalog_open_no_ingress_by_themselves(self):
        chart = yaml.safe_load((gateway.REPO / "serving/chart/values.yaml").read_text())
        self.assertEqual(chart["network"]["ingressFrom"], [])
        entries = sorted((gateway.REPO / "serving/catalog").glob("*/*.yaml"))
        for path in entries:
            if path.parent.name in ("local", "prod"):
                self.assertNotIn("network", yaml.safe_load(path.read_text()), path.name)


class ReplicaTest(unittest.TestCase):
    """Two Envoy replicas of the model gateway, apart where possible (005 T011)."""

    OWNER = {"gateway.envoyproxy.io/owning-gateway-name": "models"}

    def test_every_profile_runs_two_replicas(self):
        for docs in [gateway.render(), gateway.local()]:
            (proxy,) = gateway.kind(docs, "EnvoyProxy")
            kubernetes = proxy["spec"]["provider"]["kubernetes"]
            self.assertEqual(kubernetes["envoyDeployment"]["replicas"], 2)
            self.assertEqual(kubernetes["envoyPDB"], {"minAvailable": 1})
            # Preferred, not required: a one node cluster still runs both.
            affinity = kubernetes["envoyDeployment"]["pod"]["affinity"]["podAntiAffinity"]
            (term,) = affinity["preferredDuringSchedulingIgnoredDuringExecution"]
            self.assertNotIn("requiredDuringSchedulingIgnoredDuringExecution", affinity)
            self.assertEqual(term["podAffinityTerm"], {
                "topologyKey": "kubernetes.io/hostname", "labelSelector": {"matchLabels": self.OWNER}})


class RuntimeTest(unittest.TestCase):
    """The rendered chart in Agent Router and Envoy with a fake model server (005 T010, T023); needs docker."""

    @classmethod
    def setUpClass(cls):
        cls.gateway = standalone.Gateway(cls)

    def test_the_standalone_image_is_the_pinned_agent_router(self):
        chart = yaml.safe_load((gateway.REPO / "platform/network/agent-router/Chart.yaml").read_text())
        versions = {d["name"]: d["version"] for d in chart["dependencies"]}
        self.assertEqual(versions["ai-gateway-helm"], standalone.AIGW_VERSION)

    def test_rights_are_checked(self):
        for model, groups, status in [("general", None, 401), ("general", ["hr"], 403), ("qwen-closed", ["support"], 403),
                                      ("code", ["support"], 403), ("deepseek", ["developers"], 403)]:
            self.assertEqual(self.gateway.post(model, groups)[0], status, (model, groups))

    def test_the_model_name_chooses_the_server(self):
        for model, groups, server in [("code", ["developers"], "deepseek"), ("reasoning", ["developers"], "deepseek"),
                                      ("general", ["support"], "qwen-shared"), ("qwen-closed", ["hr"], "qwen-closed")]:
            self.assertEqual(self.gateway.sent(model, groups)["model"], server, model)

    def test_each_department_reaches_the_model_with_its_own_cache_salt(self):
        forged = {"x-department": "hr", "x-authz-tenant-id": "management"}
        for model, groups in [("general", SHARED[:-1]), ("qwen-closed", CLOSED)]:
            for group in groups:
                for mode, thinking in [({}, False), ({"x-reasoning": "on"}, True)]:
                    sent = self.gateway.sent(model, [group], {**forged, **mode}, cache_salt="developers")
                    got = (sent.get("cache_salt"), sent["chat_template_kwargs"]["enable_thinking"])
                    self.assertEqual(got, (group, thinking), (model, group, mode))

    def test_a_role_without_a_department_shares_no_cache_with_one(self):
        sent = self.gateway.sent("general", ["platform-admins"], {"x-department": "hr"}, cache_salt="support")
        self.assertEqual(sent["cache_salt"], "no-department-general")

    def test_developer_routes_keep_the_developers_salt(self):
        for model in ["code", "reasoning"]:
            self.assertEqual(self.gateway.sent(model, ["developers"], cache_salt="hr")["cache_salt"], "developers", model)

    def wait_for(self, event, prompt, seconds):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if (event, prompt) in self.gateway.events():
                return True
            time.sleep(0.1)
        return False

    def open(self, prompt, **fields):
        body = {"model": "general", "messages": [{"role": "user", "content": prompt}], **fields}
        connection = http.client.HTTPConnection(*self.gateway.address, timeout=30)
        self.addCleanup(connection.close)
        connection.request("POST", gateway.CHAT, json.dumps(body), self.gateway.headers(["support"]))
        return connection

    def test_a_client_that_stays_lets_the_generation_finish(self):
        connection = self.open("stream kept", stream=True)
        self.assertIn(b"[DONE]", connection.getresponse().read())
        self.assertTrue(self.wait_for("finished", "stream kept", 10))
        self.assertNotIn(("cancelled", "stream kept"), self.gateway.events())

    def test_closing_a_stream_stops_the_generation(self):
        connection = self.open("stream closed", stream=True)
        sock = connection.sock
        response = connection.getresponse()
        self.assertTrue(response.readline().startswith(b"data: "))
        sock.shutdown(socket.SHUT_RDWR)
        self.assertTrue(self.wait_for("cancelled", "stream closed", 3))
        self.assertNotIn(("finished", "stream closed"), self.gateway.events())

    def test_closing_before_the_answer_stops_the_generation(self):
        connection = self.open("wait closed")
        self.assertTrue(self.wait_for("started", "wait closed", 10))
        connection.sock.shutdown(socket.SHUT_RDWR)
        self.assertTrue(self.wait_for("cancelled", "wait closed", 3))
        self.assertNotIn(("finished", "wait closed"), self.gateway.events())


def egress(docs):
    found = []
    for policy in gateway.kind(docs, "NetworkPolicy"):
        for rule in policy["spec"]["egress"]:
            for peer in rule["to"]:
                namespace = peer.get("namespaceSelector", {}).get("matchLabels", {}).get("kubernetes.io/metadata.name")
                instance = peer.get("podSelector", {}).get("matchLabels", {}).get("app.kubernetes.io/instance")
                if namespace in (None, "kube-system"):
                    continue
                found.append((f"{namespace}/{instance}" if instance else namespace, rule["ports"][0]["port"]))
    return found


def strict(schema):
    if not isinstance(schema, dict):
        return schema
    if schema.get("x-kubernetes-int-or-string"):
        return {"anyOf": [{"type": "integer"}, {"type": "string"}]}
    result = {k: strict(v) for k, v in schema.items() if k not in ("properties", "items", "additionalProperties")}
    if "properties" in schema:
        result["properties"] = {k: strict(v) for k, v in schema["properties"].items()}
        if not schema.get("x-kubernetes-preserve-unknown-fields"):
            result["additionalProperties"] = False
    if "items" in schema:
        result["items"] = strict(schema["items"])
    if isinstance(schema.get("additionalProperties"), dict):
        result["additionalProperties"] = strict(schema["additionalProperties"])
    return result


class SchemaTest(unittest.TestCase):
    """Validates the render against the CRDs of the pinned charts; downloads them."""

    def test_render_matches_the_pinned_crds(self):
        chart = yaml.safe_load((gateway.REPO / "platform/network/agent-router/Chart.yaml").read_text())
        versions = {d["name"]: d["version"] for d in chart["dependencies"]}
        with tempfile.TemporaryDirectory() as directory:
            work = pathlib.Path(directory)
            crds = []
            for name, options in [("ai-gateway-crds-helm", []),
                                  ("gateway-crds-helm", ["--set", "crds.envoyGateway.enabled=true",
                                                         "--set", "crds.gatewayAPI.enabled=true",
                                                         "--set", "crds.gatewayAPI.channel=standard"])]:
                run("helm", "pull", f"oci://docker.io/envoyproxy/{name}", "--version", versions[name], "--destination", directory)
                out = run("helm", "template", "crds", str(work / f"{name}-{versions[name]}.tgz"), *options)
                crds += [d for d in yaml.safe_load_all(out) if d and d["kind"] == "CustomResourceDefinition"]
            for crd in crds:
                for version in crd["spec"]["versions"]:
                    schema = strict(version["schema"]["openAPIV3Schema"])
                    schema["properties"]["metadata"] = {"type": "object"}
                    file = f"{crd['spec']['names']['kind'].lower()}-{crd['spec']['group']}-{version['name']}.json"
                    (work / file).write_text(json.dumps(schema))
            # The second render has the semantic cache on (005 T047).
            for i, options in enumerate([(), ("--set", "semanticCache.enabled=true")]):
                (work / f"render-{i}.yaml").write_text(yaml.safe_dump_all(gateway.render(*options)))
                run("kubeconform", "-strict", "-schema-location", "default", "-schema-location",
                    str(work / "{{.ResourceKind}}-{{.Group}}-{{.ResourceAPIVersion}}.json"), str(work / f"render-{i}.yaml"))


def run(*args):
    result = subprocess.run(args, capture_output=True, encoding="utf-8", check=False)
    if result.returncode:
        raise AssertionError(f"{args[0]}: {result.stdout}{result.stderr}")
    return result.stdout


if __name__ == "__main__":
    unittest.main()
