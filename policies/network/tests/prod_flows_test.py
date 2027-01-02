#!/usr/bin/env python3
"""Checks the allow rules of the prod renders under the default deny (003 T018; needs helm, network)."""

import pathlib
import sys
import unittest

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "policies" / "exceptions" / "tests"))
import prod_render_test as render  # noqa: E402

NAMESPACE_KEY = "kubernetes.io/metadata.name"
CILIUM_NAMESPACE = "io.kubernetes.pod.namespace"
KINDS = {"NetworkPolicy", "CiliumNetworkPolicy"}
# The storage policy is applied by hand (platform/data/storage/prod/README.md), not rendered.
BY_HAND = (ROOT / "platform/data/storage/prod/network-policy.yaml",)
def created_at_run_time():
    """Pods that operators and controllers create, with the labels the policies select them by."""
    yield "envoy-gateway-system", {"app.kubernetes.io/name": "envoy", "app.kubernetes.io/component": "proxy",
                                   "gateway.envoyproxy.io/owning-gateway-name": "models"}
    yield "postgres", {"cnpg.io/cluster": "keycloak-db", "cnpg.io/podRole": "instance"}
    for document in render.operands():
        if document["kind"] == "Pod":
            yield "gpu-operator", document["metadata"]["labels"]


def matches(selector, labels):
    selector = selector or {}
    if any(labels.get(k) != v for k, v in selector.get("matchLabels", {}).items()):
        return False
    for expression in selector.get("matchExpressions", []):
        present = expression["key"] in labels
        if expression["operator"] == "Exists" and not present:
            return False
        if expression["operator"] == "In" and labels.get(expression["key"]) not in expression["values"]:
            return False
    return True


def plain(selector):
    """A Cilium selector without its source prefix."""
    return {"matchLabels": {k.removeprefix("k8s:"): v for k, v in selector.get("matchLabels", {}).items()},
            "matchExpressions": [{**e, "key": e["key"].removeprefix("k8s:")}
                                 for e in selector.get("matchExpressions", [])]}


def rules(policy, direction):
    """(peers, ports) per rule; a peer is (namespace or None for any, pod selector)."""
    own = policy["metadata"]["namespace"]
    for rule in policy["spec"].get(direction) or []:
        if policy["kind"] == "NetworkPolicy":
            peers = []
            for peer in rule.get("from" if direction == "ingress" else "to", []):
                if "ipBlock" in peer:
                    continue
                namespaces = peer.get("namespaceSelector")
                if namespaces is None:
                    names = [own]
                elif NAMESPACE_KEY in namespaces.get("matchLabels", {}):
                    names = [namespaces["matchLabels"][NAMESPACE_KEY]]
                else:
                    names = next(e["values"] for e in namespaces["matchExpressions"] if e["key"] == NAMESPACE_KEY)
                peers += [(name, peer.get("podSelector")) for name in names]
            anyone = not rule.get("from" if direction == "ingress" else "to")
            ports = [p["port"] for p in rule.get("ports", [])]
        else:
            peers = []
            for endpoint in rule.get("fromEndpoints" if direction == "ingress" else "toEndpoints", []):
                selector = plain(endpoint)
                namespace = selector["matchLabels"].pop(CILIUM_NAMESPACE, None)
                if namespace is None and not any(e["key"] == CILIUM_NAMESPACE for e in selector["matchExpressions"]):
                    namespace = own
                selector["matchExpressions"] = [e for e in selector["matchExpressions"] if e["key"] != CILIUM_NAMESPACE]
                peers.append((namespace, selector))
            anyone = False
            ports = [int(p["port"]) for entry in rule.get("toPorts", []) for p in entry["ports"]]
        yield anyone, peers, ports


class Flows(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.policies, cls.pods = [], list(created_at_run_time())
        rendered = render.render_prod(KINDS | render.CHECKED)
        rendered += [d for path in BY_HAND for d in render.documents(path)]
        for document in rendered:
            if document["kind"] in KINDS:
                cls.policies.append(document)
            # A workload scaled to zero, like the ApplicationSet controller, has no pod to open.
            elif document["kind"] != "ConfigMap" and document["spec"].get("replicas") != 0:
                spec = document["spec"].get("jobTemplate", {}).get("spec", document["spec"])
                template = spec.get("template", document)
                cls.pods.append((document["metadata"]["namespace"], template["metadata"].get("labels", {})))

    def selecting(self, namespace, labels):
        for policy in self.policies:
            spec = policy["spec"]
            selector = spec.get("podSelector") if policy["kind"] == "NetworkPolicy" else plain(spec["endpointSelector"])
            if policy["metadata"]["namespace"] == namespace and matches(selector, labels):
                yield policy

    def test_every_workload_has_an_allow_rule(self):
        closed = [f"{namespace}/{labels}" for namespace, labels in self.pods
                  if namespace != "kube-system" and not any(
                      any(p["spec"].get(d) and any(p["spec"][d]) for d in ("ingress", "egress"))
                      for p in self.selecting(namespace, labels))]
        self.assertEqual(closed, [])

    def test_what_a_pod_may_call_also_admits_it(self):
        closed = set()
        for namespace, labels in self.pods:
            for policy in self.selecting(namespace, labels):
                for _, peers, ports in rules(policy, "egress"):
                    for peer_namespace, selector in peers:
                        for target_namespace, target in self.pods:
                            if peer_namespace not in (None, target_namespace) or not matches(selector, target) \
                                    or target_namespace == "kube-system":
                                continue
                            for port in ports:
                                admitted = any(
                                    (port in allowed or not allowed) and (anyone or any(
                                        ns in (None, namespace) and matches(peer, labels) for ns, peer in sources))
                                    for other in self.selecting(target_namespace, target)
                                    for anyone, sources, allowed in rules(other, "ingress"))
                                if not admitted:
                                    closed.add(f"{policy['metadata']['name']} -> {target_namespace}:{port}")
        self.assertEqual(sorted(closed), [])


if __name__ == "__main__":
    unittest.main()
