#!/usr/bin/env python3
"""Checks that the agent role only reads and never reaches secrets (007 T033, SC-006)."""

import copy
import pathlib
import sys
import unittest

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
ROLE = ROOT / "platform" / "security" / "agent-access" / "role.yaml"

READ_VERBS = {"get", "list", "watch"}
# Every readable resource is listed here, so a new one needs a change of this test.
ALLOWED = {
    "": {"events", "namespaces", "nodes", "persistentvolumeclaims", "pods", "pods/log", "services"},
    "apps": {"daemonsets", "deployments", "replicasets", "statefulsets"},
    "autoscaling": {"horizontalpodautoscalers"},
    "batch": {"cronjobs", "jobs"},
    "events.k8s.io": {"events"},
    "policy": {"poddisruptionbudgets"},
}


def violations(document):
    """Returns why a role manifest breaks the read-only contract."""
    if document.get("kind") != "ClusterRole":
        return [f"kind is {document.get('kind')}, not ClusterRole"]
    found = []
    if "aggregationRule" in document:
        found.append("aggregationRule adds rules of other roles")
    labels = (document.get("metadata") or {}).get("labels") or {}
    if any(label.startswith("rbac.authorization.k8s.io/aggregate-to-") for label in labels):
        found.append("aggregation label extends built-in roles")
    rules = document.get("rules") or []
    if not rules:
        found.append("no rules")
    for rule in rules:
        if set(rule) - {"apiGroups", "resources", "verbs"}:
            found.append(f"unsupported keys {sorted(set(rule))}")
        extra = set(rule.get("verbs", [])) - READ_VERBS
        if extra or not rule.get("verbs"):
            found.append(f"verbs {sorted(extra)}")
        for group in rule.get("apiGroups", []):
            denied = set(rule.get("resources", [])) - ALLOWED.get(group, set())
            if denied or group not in ALLOWED:
                found.append(f"group {group!r}: resources {sorted(denied)}")
        if not rule.get("apiGroups") or not rule.get("resources"):
            found.append("rule without apiGroups or resources")
    return found


class RoleTest(unittest.TestCase):
    def setUp(self):
        documents = [d for d in yaml.safe_load_all(ROLE.read_text(encoding="utf-8")) if d]
        self.assertEqual(len(documents), 1, "role.yaml holds only the role")
        self.role = documents[0]

    def test_role_is_read_only(self):
        self.assertEqual(violations(self.role), [])

    def test_reads_state_logs_and_events(self):
        readable = {(g, r) for rule in self.role["rules"] for g in rule["apiGroups"] for r in rule["resources"]}
        for wanted in (("", "pods"), ("", "pods/log"), ("", "events"), ("apps", "deployments")):
            self.assertIn(wanted, readable)

    def test_bad_roles_are_rejected(self):
        def rule(resource, verb="get", group=""):
            return {"apiGroups": [group], "resources": [resource], "verbs": [verb]}

        bad = [rule(r) for r in (
            "secrets", "nodes/proxy", "pods/exec", "pods/portforward", "pods/attach", "pods/proxy",
            "services/proxy", "serviceaccounts/token", "configmaps", "*", "pods/*",
        )]
        bad += [rule("pods", verb) for verb in (
            "create", "update", "patch", "delete", "deletecollection", "impersonate", "escalate", "bind", "*",
        )]
        bad += [rule("pods", group="*"), rule("serviceaccounts", "impersonate")]
        bad.append({"nonResourceURLs": ["*"], "verbs": ["get"]})
        for extra in bad:
            with self.subTest(rule=extra):
                role = copy.deepcopy(self.role)
                role["rules"].append(extra)
                self.assertNotEqual(violations(role), [])

    def test_aggregation_is_rejected(self):
        role = copy.deepcopy(self.role)
        role["metadata"]["labels"] = {"rbac.authorization.k8s.io/aggregate-to-view": "true"}
        self.assertNotEqual(violations(role), [])


if __name__ == "__main__":
    sys.exit(unittest.main())
