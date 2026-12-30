#!/usr/bin/env python3
"""Offline checks of the default deny (003 T017)."""

import pathlib
import unittest

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
DENY = ROOT / "policies" / "network" / "default-deny.yaml"

class DefaultDeny(unittest.TestCase):
    def policy(self):
        self.assertTrue(DENY.is_file(), f"{DENY.relative_to(ROOT)} is missing")
        documents = [d for d in yaml.safe_load_all(DENY.read_text(encoding="utf-8")) if d]
        self.assertEqual([d["kind"] for d in documents], ["CiliumClusterwideNetworkPolicy"])
        return documents[0]["spec"]

    def test_both_directions_are_denied_and_nothing_is_allowed(self):
        spec = self.policy()
        self.assertEqual(set(spec), {"endpointSelector", "ingress", "egress"})
        self.assertEqual((spec["ingress"], spec["egress"]), ([{}], [{}]))

    def test_every_pod_outside_kube_system_is_selected(self):
        # Exists keeps the identities of the gateway and the nodes, which have no namespace, out of the rule.
        key = "k8s:io.kubernetes.pod.namespace"
        self.assertEqual(self.policy()["endpointSelector"], {"matchExpressions": [
            {"key": key, "operator": "Exists"},
            {"key": key, "operator": "NotIn", "values": ["kube-system"]},
        ]})


if __name__ == "__main__":
    unittest.main()
