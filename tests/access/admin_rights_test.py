#!/usr/bin/env python3
"""Offline checks of the one-hour administrator rights (003 T024)."""

import pathlib
import unittest

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
DIRECTORY = ROOT / "platform" / "security" / "admin-access"
ACCOUNT = "platform-admin"
NAMESPACE = "admin-access"
WRITES = {"create", "update", "patch", "delete", "deletecollection"}


def documents(kind):
    found = []
    for path in sorted(DIRECTORY.glob("*.yaml")):
        found += [d for d in yaml.safe_load_all(path.read_text(encoding="utf-8")) if d and d["kind"] == kind]
    return found


def rules(kind):
    return [rule for role in documents(kind) for rule in role["rules"]]


class Rights(unittest.TestCase):
    def test_elevated_account_cannot_read_secrets_or_raise_its_rights(self):
        granted = rules("ClusterRole")
        self.assertTrue(granted, "no role for the elevated account")
        for rule in granted:
            self.assertNotIn("*", rule["apiGroups"] + rule["resources"] + rule["verbs"])
            self.assertFalse({"impersonate", "escalate", "bind"} & set(rule["verbs"]))
            for resource in rule["resources"]:
                self.assertNotIn(resource, ("secrets", "serviceaccounts/token", "pods/exec", "pods/attach",
                                            "pods/portforward", "nodes/proxy"))
                self.assertNotIn("rolebindings", resource)

    def test_writes_are_limited_to_restart_scale_and_cordon(self):
        written = {(group, resource, verb) for rule in rules("ClusterRole") for group in rule["apiGroups"]
                   for resource in rule["resources"] for verb in rule["verbs"] if verb in WRITES}
        self.assertEqual(written, {
            ("", "pods", "delete"), ("", "pods/eviction", "create"), ("", "nodes", "patch"),
            ("apps", "deployments/scale", "patch"), ("apps", "statefulsets/scale", "patch"),
        })

    def test_only_administrators_may_ask_for_a_token_of_that_account(self):
        self.assertEqual(rules("Role"), [{"apiGroups": [""], "resources": ["serviceaccounts/token"],
                                          "resourceNames": [ACCOUNT], "verbs": ["create"]}])
        binding = documents("RoleBinding")
        self.assertEqual([b["subjects"] for b in binding], [[{
            "apiGroup": "rbac.authorization.k8s.io", "kind": "Group", "name": "oidc:platform-admins"}]])
        cluster = documents("ClusterRoleBinding")
        self.assertEqual([b["subjects"] for b in cluster], [[{
            "kind": "ServiceAccount", "name": ACCOUNT, "namespace": NAMESPACE}]])

    def test_admission_limits_the_lifetime_and_other_ways_to_a_token(self):
        policies = {p["metadata"]["name"]: p["spec"] for p in documents("ValidatingAdmissionPolicy")}
        self.assertEqual(set(policies), {"admin-token-lifetime", "admin-no-pods", "admin-no-token-secrets"})
        for spec in policies.values():
            self.assertEqual(spec["failurePolicy"], "Fail")
        lifetime = policies["admin-token-lifetime"]["validations"][0]["expression"]
        self.assertIn("<= 3600", lifetime)
        bindings = documents("ValidatingAdmissionPolicyBinding")
        self.assertEqual({b["spec"]["policyName"] for b in bindings}, set(policies))
        for binding in bindings:
            self.assertEqual(binding["spec"]["validationActions"], ["Deny"])

    def test_nothing_mounts_the_token(self):
        self.assertEqual([a["automountServiceAccountToken"] for a in documents("ServiceAccount")], [False])


if __name__ == "__main__":
    unittest.main()
