#!/usr/bin/env python3
"""Department metric label from the verified token group, without a cluster (004 T032)."""

import unittest

import yaml
from lupa.luajit21 import LuaRuntime

import render as gateway

HEADER = "x-department"
METRICS = gateway.REPO / "apps" / "gateway" / "metrics.yaml"
ROUTER = gateway.REPO / "platform" / "network" / "agent-router" / "values.yaml"
CLOSED = ["hr", "accounting", "management"]
IGNORED = ["platform-admins", "gpu-operators"]
UNIQUE_KEYS = gateway.REPO / "apps" / "gateway" / "unique-keys.lua"


def policies(docs):
    return gateway.kind(docs, "EnvoyExtensionPolicy")


def scripts(docs):
    (policy,) = policies(docs)
    return [script["inline"].strip() for script in policy["spec"]["lua"]]


def department(docs, groups=None, client=None, provider="keycloak"):
    """Runs the rendered filter and returns every x-department value left on the request."""
    script, _ = scripts(docs)
    lua = LuaRuntime(unpack_returned_tuples=True)
    lua.execute(script)
    claims = None if groups is None else lua.table_from({provider: lua.table_from({"groups": lua.table_from(groups)})})
    run = lua.eval("""
        function(jwt, client)
          local values = {client}
          local headers = {}
          function headers:remove(name) assert(name == "x-department"); values = {} end
          function headers:add(name, value) assert(name == "x-department"); values[#values + 1] = value end
          local metadata = {get = function(_, key) if key == "envoy.filters.http.jwt_authn" then return jwt end end}
          local info = {dynamicMetadata = function() return metadata end}
          envoy_on_request({headers = function() return headers end, streamInfo = function() return info end})
          return table.concat(values, ",")
        end
    """)
    return run(claims, client)


class DepartmentTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.docs = gateway.render()

    def test_every_group_is_mapped_or_ignored(self):
        config = yaml.safe_load(METRICS.read_text())["department"]
        self.assertEqual(config["header"], HEADER)
        self.assertEqual(config["groups"][: len(CLOSED)], CLOSED)
        self.assertEqual(config["ignored"], IGNORED)
        self.assertEqual(sorted(config["groups"] + config["ignored"]), sorted(gateway.GROUPS))

    def test_policy_covers_the_whole_gateway(self):
        (policy,) = policies(self.docs)
        self.assertEqual(policy["spec"]["targetRefs"], [{"group": "gateway.networking.k8s.io", "kind": "Gateway", "name": "models"}])

    def test_one_policy_holds_every_lua_script(self):
        # Envoy Gateway attaches one EnvoyExtensionPolicy per target; a second one is rejected as conflicted.
        limits = gateway.REPO / "apps" / "gateway" / "file-limits" / "values.yaml"
        first, second, third = scripts(gateway.render("-f", str(limits)))
        self.assertIn(HEADER, first)
        self.assertEqual(second, UNIQUE_KEYS.read_text().strip())
        self.assertEqual(third, yaml.safe_load(limits.read_text())["fileLimits"]["lua"].strip())

    def test_department_is_the_verified_group(self):
        for group in gateway.GROUPS:
            self.assertEqual(department(self.docs, [group]), "" if group in IGNORED else group, group)

    def test_several_groups_give_one_value_and_closed_wins(self):
        self.assertEqual(department(self.docs, ["developers", "hr"]), "hr")
        self.assertEqual(department(self.docs, ["support", "developers"]), "developers")
        self.assertEqual(department(self.docs, ["platform-admins", "sales"]), "sales")

    def test_client_header_is_never_used(self):
        for groups, expected in [(["support"], "support"), (["platform-admins"], ""), (["unknown"], ""), (None, "")]:
            self.assertEqual(department(self.docs, groups, client="hr"), expected, groups)
        self.assertEqual(department(self.docs, ["support"], provider="other"), "")

    def test_client_header_is_removed_before_any_filter(self):
        for docs in [self.docs, gateway.local()]:
            (policy,) = gateway.kind(docs, "ClientTrafficPolicy")
            self.assertIn(HEADER, policy["spec"]["headers"]["earlyRequestHeaders"]["remove"])

    def test_no_department_without_a_token_check(self):
        self.assertNotIn(HEADER, "".join(scripts(gateway.local())))

    def test_repeated_keys_are_refused_in_every_profile(self):
        # 005 T023: the filter itself runs in tests/gateway/unique_keys_test.py.
        script = UNIQUE_KEYS.read_text().strip()
        self.assertEqual(scripts(self.docs)[1:], [script])
        self.assertEqual(scripts(gateway.local()), [script])
        (policy,) = policies(gateway.local())
        self.assertEqual(policy["spec"]["targetRefs"], [{"group": "gateway.networking.k8s.io", "kind": "Gateway", "name": "models"}])

    def test_the_canary_release_adds_no_second_policy(self):
        # Its routes attach to the same Gateway, so the policy of the main release covers them.
        canary = gateway.REPO / "apps" / "gateway" / "canary.yaml"
        self.assertFalse(policies(gateway.render("-f", str(canary))))

    def test_header_selects_only_the_cache_salt_and_grants_no_access(self):
        def plain(rule):
            """Servers and modes of a rule, without the salt."""
            return [(ref["name"], [f for f in ref["bodyMutation"]["set"] if f["path"] != "cache_salt"]) for ref in rule["backendRefs"]]

        found = {}
        for rule in gateway.rules(self.docs):
            headers = {h["name"]: h["value"] for h in rule["matches"][0]["headers"]}
            department = headers.pop(HEADER, None)
            found.setdefault(tuple(sorted(headers.items())), {})[department] = plain(rule)
        for match, departments in found.items():
            for department, servers in departments.items():
                self.assertEqual(servers, departments[None], (match, department))
        (policy,) = gateway.kind(self.docs, "SecurityPolicy")
        self.assertNotIn(HEADER, yaml.safe_dump(policy))

    def test_controller_turns_the_header_into_the_metric_label(self):
        values = yaml.safe_load(ROUTER.read_text())
        self.assertEqual(values["ai-gateway-helm"]["controller"]["metricsRequestHeaderAttributes"], f"{HEADER}:department")
        self.assertIs(values["gateway-helm"]["config"]["envoyGateway"]["extensionApis"]["enableLua"], True)


if __name__ == "__main__":
    unittest.main()
