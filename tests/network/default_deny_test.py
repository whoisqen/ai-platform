#!/usr/bin/env python3
"""Offline checks of the default deny (003 T017) and of both ends of the directions services need (003 T018)."""

import pathlib
import unittest

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
DENY = ROOT / "policies" / "network" / "default-deny.yaml"
NAMESPACE_KEY = "kubernetes.io/metadata.name"

# Where each service of platform/ runs, as its Application or README names it.
SERVICES = {
    "platform/data/backup": "backup",
    "platform/data/postgres": "postgres",
    "platform/monitoring/alertmanager": "monitoring",
    "platform/monitoring/access-log": "log-collector",
    "platform/monitoring/grafana": "monitoring",
    "platform/monitoring/loki": "monitoring",
    "platform/monitoring/prometheus": "monitoring",
    "platform/security/external-secrets": "external-secrets",
    "platform/security/keycloak": "keycloak",
    "platform/security/openbao": "openbao",
    "platform/gpu/keda": "keda",
}
# Cilium itself uses the host network, which pod policies do not restrict.
WITHOUT_POLICY = {"platform/network/cilium"}

NAME = "app.kubernetes.io/name"
# client namespace and labels, server namespace and labels, port
FLOWS = [
    ("log-collector", {NAME: "log-collector"}, "monitoring", {NAME: "loki", "app.kubernetes.io/instance": "loki"}, 3100),
    ("monitoring", {NAME: "grafana"}, "monitoring", {NAME: "prometheus"}, 9090),
    ("monitoring", {NAME: "grafana"}, "keycloak", {NAME: "keycloak"}, 8080),
    ("monitoring", {NAME: "prometheus"}, "monitoring", {NAME: "alertmanager"}, 9093),
    ("monitoring", {NAME: "prometheus"}, "monitoring", {NAME: "kube-state-metrics"}, 8080),
    ("monitoring", {NAME: "prometheus"}, "keda", {"app": "keda-operator"}, 8080),
    ("keda", {"app": "keda-operator"}, "monitoring", {NAME: "prometheus"}, 9090),
    ("external-secrets", {NAME: "external-secrets"}, "openbao", {NAME: "openbao"}, 8200),
    ("backup", {NAME: "openbao-backup"}, "openbao", {NAME: "openbao"}, 8200),
    ("keycloak", {NAME: "keycloak"}, "postgres", {"cnpg.io/cluster": "keycloak-db"}, 5432),
]


def policies():
    for service, namespace in SERVICES.items():
        for document in yaml.safe_load_all((ROOT / service / "network-policy.yaml").read_text(encoding="utf-8")):
            if document and document["kind"] == "NetworkPolicy":
                yield document["metadata"].get("namespace", namespace), document["spec"]


def selects(selector, labels):
    wanted = (selector or {}).get("matchLabels", {})
    return all(labels.get(key) == value for key, value in wanted.items())


def names_namespace(selector, own, namespace):
    if selector is None:
        return own == namespace
    if NAMESPACE_KEY in selector.get("matchLabels", {}):
        return selector["matchLabels"][NAMESPACE_KEY] == namespace
    return any(e["key"] == NAMESPACE_KEY and e["operator"] == "In" and namespace in e["values"]
               for e in selector.get("matchExpressions", []))


def allows(namespace, labels, direction, peer_namespace, peer_labels, port):
    peers = "to" if direction == "egress" else "from"
    for own, spec in policies():
        if own != namespace or not selects(spec.get("podSelector"), labels):
            continue
        for rule in spec.get(direction) or []:
            if port not in [p["port"] for p in rule.get("ports", [])]:
                continue
            for peer in rule.get(peers, []):
                if "ipBlock" not in peer and selects(peer.get("podSelector"), peer_labels) and names_namespace(
                        peer.get("namespaceSelector"), own, peer_namespace):
                    return True
    return False


def exact_rules(spec, direction, own):
    """Every (namespace, pod labels, port/protocol) a policy opens; "*" is any, and unknown fields are refused."""
    key = "from" if direction == "ingress" else "to"
    found = set()
    for rule in spec.get(direction) or []:
        if set(rule) - {key, "ports"}:
            raise ValueError(f"unsupported rule {rule}")
        peers = []
        for peer in rule.get(key) or []:
            if not peer or set(peer) - {"namespaceSelector", "podSelector"}:
                raise ValueError(f"unsupported peer {peer}")
            namespaces = exact_namespaces(peer["namespaceSelector"]) if "namespaceSelector" in peer else [own]
            labels = exact_labels(peer["podSelector"]) if "podSelector" in peer else None
            peers += [(namespace, labels) for namespace in namespaces]
        ports = []
        for port in rule.get("ports") or []:
            if set(port) - {"port", "protocol"} or not isinstance(port.get("port"), int):
                raise ValueError(f"unsupported port {port}")
            ports.append(f"{port['port']}/{port.get('protocol', 'TCP')}")
        found |= {(*peer, port) for peer in peers or [("*", None)] for port in ports or ["*"]}
    return found


def exact_labels(selector):
    if set(selector or {}) != {"matchLabels"} or not selector["matchLabels"]:
        raise ValueError(f"unsupported selector {selector}")
    return tuple(sorted(selector["matchLabels"].items()))


def exact_namespaces(selector):
    if set(selector or {}) == {"matchExpressions"} and len(selector["matchExpressions"]) == 1:
        (expression,) = selector["matchExpressions"]
        if (expression.get("key"), expression.get("operator")) == (NAMESPACE_KEY, "In") and expression.get("values"):
            return expression["values"]
    labels = dict(exact_labels(selector))
    if set(labels) != {NAMESPACE_KEY}:
        raise ValueError(f"unsupported namespace selector {selector}")
    return [labels[NAMESPACE_KEY]]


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


class Directions(unittest.TestCase):
    def test_every_service_chart_describes_its_directions(self):
        missing = [str(chart.parent.relative_to(ROOT)) for chart in sorted(ROOT.glob("platform/*/**/Chart.yaml"))
                   if "charts" not in chart.parts and not (chart.parent / "network-policy.yaml").is_file()]
        self.assertEqual(set(missing) - WITHOUT_POLICY, set())

    def test_both_ends_of_every_flow_allow_it(self):
        closed = []
        for source, client, target, server, port in FLOWS:
            name = f"{source}/{list(client.values())[0]} -> {target}/{list(server.values())[0]}:{port}"
            if not allows(source, client, "egress", target, server, port):
                closed.append(f"{name} egress")
            if not allows(target, server, "ingress", source, client, port):
                closed.append(f"{name} ingress")
        self.assertEqual(closed, [])

    def test_the_cilium_gateway_reaches_the_login_page(self):
        # Traffic of the Cilium gateway has the reserved identity ingress, not the labels of a pod or namespace.
        documents = [d for d in yaml.safe_load_all(
            (ROOT / "platform/security/keycloak/network-policy.yaml").read_text(encoding="utf-8")) if d]
        rules = [rule for d in documents if d["kind"] == "CiliumNetworkPolicy"
                 and d["metadata"]["namespace"] == "keycloak"
                 and selects(d["spec"]["endpointSelector"], {NAME: "keycloak"})
                 for rule in d["spec"].get("ingress", []) if rule.get("fromEntities") == ["ingress"]]
        self.assertEqual([rule.get("toPorts") for rule in rules], [[{"ports": [{"port": "8080", "protocol": "TCP"}]}]])

    def test_keycloak_admits_the_clients_that_call_it_inside_the_cluster(self):
        # apps/gateway reads the signing keys and apps/librechat refreshes tokens; their own policies allow the egress.
        owner = "gateway.envoyproxy.io/owning-gateway-name"
        clients = [("envoy-gateway-system", {owner: "models"}), ("librechat", {NAME: "librechat"})]
        for namespace, labels in clients:
            self.assertTrue(allows("keycloak", {NAME: "keycloak"}, "ingress", namespace, labels, 8080), namespace)
            self.assertFalse(allows("keycloak", {NAME: "keycloak"}, "ingress", namespace, {NAME: "other"}, 8080), namespace)

    def test_the_namespace_of_the_gateway_object_is_not_a_client(self):
        # It holds cert-manager only.
        self.assertFalse(allows("keycloak", {NAME: "keycloak"}, "ingress", "ingress", {NAME: "cert-manager"}, 8080))


class ExactRules(unittest.TestCase):
    PEER = {"podSelector": {"matchLabels": {NAME: "a"}}}
    PORT = {"protocol": "TCP", "port": 80}

    def read(self, peer, port):
        return exact_rules({"egress": [{"to": [peer], "ports": [port]}]}, "egress", "own")

    def test_a_bounded_rule_is_read(self):
        self.assertEqual(self.read(self.PEER, self.PORT), {("own", ((NAME, "a"),), "80/TCP")})

    def test_a_rule_without_peers_or_ports_is_open_to_any(self):
        self.assertEqual(exact_rules({"egress": [{}]}, "egress", "own"), {("*", None, "*")})

    def test_fields_that_widen_a_rule_are_refused(self):
        for peer, port in [(self.PEER, {**self.PORT, "endPort": 65535}),
                           ({**self.PEER, "namespaceSelector": {}}, self.PORT),
                           ({"podSelector": {}}, self.PORT),
                           ({"ipBlock": {"cidr": "0.0.0.0/0"}}, self.PORT)]:
            with self.assertRaises(ValueError, msg=f"{peer} {port}"):
                self.read(peer, port)


if __name__ == "__main__":
    unittest.main()
