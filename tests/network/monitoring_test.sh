#!/usr/bin/env bash
# Evaluates the NetworkPolicies of the monitoring services offline: allowed and forbidden directions (004 T003).
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/../.."

# Not evaluated: policies that templates render (the Alertmanager receivers, the simulator replicas).
# POLICY_ROOT points at another copy of platform/monitoring, to prove the check can fail.
python3 -B - "${POLICY_ROOT:-platform/monitoring}" <<'PY'
import pathlib
import sys

import yaml

root = pathlib.Path(sys.argv[1])
NS_LABEL = "kubernetes.io/metadata.name"


def pod(namespace, **labels):
    return {"ns": namespace, "labels": {key.replace("_", "/"): value for key, value in labels.items()}}


def named(namespace, name, **extra):
    return {"ns": namespace, "labels": {"app.kubernetes.io/name": name, **extra}}


PODS = {
    "prometheus": named("monitoring", "prometheus"),
    "grafana": named("monitoring", "grafana"),
    "loki": named("monitoring", "loki", **{"app.kubernetes.io/instance": "loki"}),
    "alertmanager": named("monitoring", "alertmanager"),
    "kube-state-metrics": named("monitoring", "kube-state-metrics"),
    "keda": pod("keda", app="keda-operator"),
    "simulator": {"ns": "models", "labels": {"app.kubernetes.io/instance": "local-simulator"}},
    "dns": pod("kube-system", **{"k8s-app": "kube-dns"}),
    "langfuse-web": named("langfuse", "langfuse", app="web"),
    "langfuse-worker": named("langfuse", "langfuse", app="worker"),
    "langfuse-clickhouse": named("langfuse", "langfuse-clickhouse"),
    "langfuse-redis": named("langfuse", "redis"),
    "langfuse-retention": named("langfuse", "langfuse-retention"),
    "langfuse-db": pod("postgres", **{"cnpg.io/cluster": "langfuse-db"}),
    "models-envoy": pod("envoy-gateway-system", **{"gateway.envoyproxy.io/owning-gateway-name": "models"}),
    "librechat": named("librechat", "librechat"),
    "langfuse-stranger": named("langfuse", "stranger"),
    "stranger": named("monitoring", "stranger"),
    "outsider": named("default", "prometheus"),
    # An address outside the cluster: only ipBlock rules and rules without "to" reach it.
    "internet": None,
}

ALLOWED = [
    ("grafana", "prometheus", 9090),
    ("keda", "prometheus", 9090),
    ("prometheus", "alertmanager", 9093),
    ("prometheus", "kube-state-metrics", 8080),
    ("prometheus", "keda", 8080),
    ("prometheus", "simulator", 8000),
    ("loki", "loki", 9095),
    ("prometheus", "loki", 3100),
    *[(name, "dns", 53) for name in ("prometheus", "grafana", "loki", "alertmanager")],
    ("models-envoy", "langfuse-web", 3000),
    ("librechat", "langfuse-web", 3000),
    *[(name, "langfuse-clickhouse", port) for name in ("langfuse-web", "langfuse-worker") for port in (8123, 9000)],
    *[(name, "langfuse-redis", 6379) for name in ("langfuse-web", "langfuse-worker")],
    *[(name, "langfuse-db", 5432) for name in ("langfuse-web", "langfuse-worker")],
    ("langfuse-retention", "langfuse-clickhouse", 8123),
    *[(name, "dns", 53) for name in ("langfuse-web", "langfuse-worker", "langfuse-retention")],
]

FORBIDDEN = [
    ("outsider", "prometheus", 9090),
    ("stranger", "prometheus", 9090),
    ("stranger", "alertmanager", 9093),
    ("grafana", "alertmanager", 9093),
    ("alertmanager", "prometheus", 9090),
    ("loki", "prometheus", 9090),
    ("stranger", "loki", 3100),
    ("outsider", "loki", 3100),
    ("kube-state-metrics", "loki", 3100),
    ("stranger", "kube-state-metrics", 8080),
    ("stranger", "keda", 8080),
    # Grafana has no Loki data source because of CVE-2026-111019; Prometheus gets the HTTP port only (004 T006).
    ("grafana", "loki", 3100),
    ("prometheus", "loki", 9095),
    # Alertmanager is left out: templates/receivers-network.yaml opens public 443 for its receivers.
    *[(name, "internet", 443) for name in ("prometheus", "grafana", "loki", "kube-state-metrics")],
    *[(name, "langfuse-web", 3000) for name in ("outsider", "stranger", "langfuse-stranger")],
    *[("langfuse-stranger", name, port) for name, port in
      (("langfuse-clickhouse", 8123), ("langfuse-redis", 6379), ("langfuse-db", 5432))],
    ("langfuse-retention", "langfuse-redis", 6379),
    ("langfuse-retention", "langfuse-db", 5432),
    ("langfuse-clickhouse", "langfuse-web", 3000),
    # The storage address of a profile is added by the chart template, which is not evaluated here.
    *[(name, "internet", 443) for name in
      ("langfuse-web", "langfuse-worker", "langfuse-clickhouse", "langfuse-redis", "langfuse-retention")],
]

# KEDA queries Prometheus, so its own policy decides that direction too.
files = [(path, "monitoring") for path in sorted(root.glob("*/network-policy.yaml"))]
if not files:
    sys.exit(f"FAIL: no NetworkPolicy under {root}")
files.append((pathlib.Path("platform/gpu/keda/network-policy.yaml"), "keda"))

policies = []
for path, namespace in files:
    for doc in yaml.safe_load_all(path.read_text(encoding="utf-8")):
        if doc and doc["kind"] == "NetworkPolicy":
            doc["metadata"].setdefault("namespace", namespace)
            policies.append(doc)


def matches(selector, labels):
    for key, value in (selector or {}).get("matchLabels", {}).items():
        if labels.get(key) != value:
            return False
    for expression in (selector or {}).get("matchExpressions", []):
        if expression["operator"] != "In":
            sys.exit(f"FAIL: unsupported selector operator {expression['operator']}")
        if labels.get(expression["key"]) not in expression["values"]:
            return False
    return True


def peer_matches(peer, other, namespace):
    if "ipBlock" in peer:
        return other is None
    if other is None:
        return False
    if "namespaceSelector" in peer:
        if not matches(peer["namespaceSelector"], {NS_LABEL: other["ns"]}):
            return False
    elif other["ns"] != namespace:
        return False
    return matches(peer.get("podSelector"), other["labels"])


def permits(subject, other, port, direction, peers_key):
    if subject is None:
        return True
    selected = [
        p for p in policies
        if p["metadata"]["namespace"] == subject["ns"]
        and direction in p["spec"]["policyTypes"]
        and matches(p["spec"]["podSelector"], subject["labels"])
    ]
    if not selected:
        return True
    for policy in selected:
        for rule in policy["spec"].get(direction.lower()) or []:
            ports = [entry["port"] for entry in rule.get("ports", [])]
            if ports and port not in ports:
                continue
            peers = rule.get(peers_key)
            if not peers or any(peer_matches(p, other, policy["metadata"]["namespace"]) for p in peers):
                return True
    return False


def allowed(source, target, port):
    a, b = PODS[source], PODS[target]
    return permits(a, b, port, "Egress", "to") and permits(b, a, port, "Ingress", "from")


failures = [f"blocked: {s} -> {t}:{p}" for s, t, p in ALLOWED if not allowed(s, t, p)]
failures += [f"open: {s} -> {t}:{p}" for s, t, p in FORBIDDEN if allowed(s, t, p)]

# Datadog uses CiliumNetworkPolicy: nothing may connect in, and the only outside names are its EU site.
datadog = root / "datadog" / "network-policy.yaml"
for doc in yaml.safe_load_all(datadog.read_text(encoding="utf-8")):
    name = doc["metadata"]["name"]
    spec = doc["spec"]
    if name == "datadog-agent" and spec["ingress"] != [{}]:
        failures.append(f"open: {name} accepts connections")
    for rule in spec["egress"]:
        for target in rule.get("toFQDNs", []):
            value = target.get("matchPattern") or target.get("matchName") or ""
            if not value.endswith(".datadoghq.eu"):
                failures.append(f"open: {name} reaches {value}")
        if {"world", "all"} & set(rule.get("toEntities", [])) or "toCIDR" in rule or "toCIDRSet" in rule:
            failures.append(f"open: {name} reaches addresses outside the cluster")

for failure in failures:
    print(f"FAIL: {failure}", file=sys.stderr)
if failures:
    sys.exit(1)
print(f"PASS: monitoring network policies ({len(ALLOWED)} allowed, {len(FORBIDDEN)} forbidden directions)")
PY
