#!/usr/bin/env bash
# Allowed and denied network directions of the chat, search, graph and indexing services (007 T004).
# Plain manifests are checked first; the gateway, backup and chat charts need helm. No profile installs these services.
set -euo pipefail

root=$(cd "$(dirname "$0")/../.." && pwd)
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

cat >"$work/directions.py" <<'PY'
import pathlib
import sys
import urllib.parse

import yaml

ROOT = pathlib.Path(sys.argv[1])
sys.path.insert(0, str(ROOT / "tests/network"))
import default_deny_test as base  # noqa: E402

RENDERED = pathlib.Path(sys.argv[2]) if len(sys.argv) > 2 else None
NAME = "app.kubernetes.io/name"
OWNER = "gateway.envoyproxy.io/owning-gateway-name"
failures = []


def load(path):
    return [doc for doc in yaml.safe_load_all(path.read_text(encoding="utf-8")) if doc]


def pod(namespace, name):
    return namespace, {NAME: name}


PODS = {
    "librechat": pod("librechat", "librechat"),
    "mongodb": pod("librechat", "librechat-mongodb"),
    "mongodb-backup": pod("backup", "mongodb-backup"),
    "indexer": pod("indexer", "indexer"),
    "mcp-search": pod("mcp", "mcp-search"),
    "mcp-graph": pod("mcp", "mcp-graph"),
    "mcp-calc": pod("mcp", "mcp-calc"),
    "qdrant": pod("qdrant", "qdrant"),
    "neo4j": pod("neo4j", "neo4j"),
    "keycloak": pod("keycloak", "keycloak"),
    "gateway": ("envoy-gateway-system", {OWNER: "models"}),
    "dns": ("kube-system", {"k8s-app": "kube-dns"}),
    # Outsiders: the gateway object namespace, strangers, and right names or namespaces with the other half wrong.
    "cert-manager": pod("ingress", "cert-manager"),
    "stranger": ("default", {}),
    "fake-librechat": pod("default", "librechat"),
    "fake-indexer": pod("default", "indexer"),
    "fake-search": pod("default", "mcp-search"),
    "fake-gateway": ("default", {OWNER: "models"}),
    "other-in-librechat": pod("librechat", "other"),
    "other-in-mcp": pod("mcp", "other"),
    "mcp-actions": pod("mcp", "mcp-actions"),
    "prometheus": pod("monitoring", "prometheus"),
}
PORTS = [53, 1064, 3080, 5432, 6333, 6334, 7474, 7687, 8000, 8080, 9000, 9090, 18000, 27017]

# client, server, port
FLOWS = {
    ("librechat", "mongodb", 27017),
    ("librechat", "keycloak", 8080),
    ("librechat", "gateway", 8080),
    ("librechat", "mcp-search", 8080),
    ("librechat", "mcp-calc", 8080),
    ("mongodb-backup", "mongodb", 27017),
    ("gateway", "keycloak", 8080),
    ("indexer", "qdrant", 6333),
    ("indexer", "neo4j", 7474),
    ("mcp-search", "qdrant", 6333),
    ("mcp-search", "keycloak", 8080),
    ("mcp-graph", "neo4j", 7474),
    ("mcp-graph", "keycloak", 8080),
    ("mcp-calc", "keycloak", 8080),
}
FLOWS |= {(client, "dns", 53) for client in ("librechat", "mongodb-backup", "indexer", "mcp-search", "mcp-graph", "mcp-calc")}
SUBJECTS = ["librechat", "mongodb", "indexer", "mcp-search", "mcp-graph", "mcp-calc", "qdrant", "neo4j"]
FILES = {
    "apps/librechat/chart/network-policy.yaml": "librechat",
    "apps/mcp-servers/network-policy.yaml": "mcp",
    "apps/indexer/network-policy.yaml": "indexer",
    "platform/data/qdrant/network-policy.yaml": "qdrant",
    "platform/data/neo4j/network-policy.yaml": "neo4j",
    "platform/security/keycloak/network-policy.yaml": "keycloak",
}

documents = []
for file, namespace in FILES.items():
    if not (ROOT / file).is_file():
        failures.append(f"FAIL: {file} is missing")
        continue
    for document in load(ROOT / file):
        documents.append((document["metadata"].get("namespace", namespace), document))
        # allows() reads NetworkPolicy only, so any other kind would open a direction unseen.
        if document["kind"] != "NetworkPolicy" and namespace != "keycloak":
            failures.append(f"FAIL: {file}: unexpected {document['kind']}")

if RENDERED:
    chat = [d for d in load(RENDERED / "librechat.yaml") if d["kind"] in ("NetworkPolicy", "CiliumNetworkPolicy")]
    order = lambda d: d["metadata"]["name"]
    if sorted(chat, key=order) != sorted(load(ROOT / "apps/librechat/chart/network-policy.yaml"), key=order):
        failures.append("FAIL: the rendered chat policies differ from the file, so the defaults open something else")
    (backup,) = [d for d in load(RENDERED / "backup.yaml")
                 if d["kind"] == "NetworkPolicy" and d["metadata"]["name"] == "mongodb-backup"]
    documents.append(("backup", backup))
    (gateway,) = [d for d in load(RENDERED / "gateway.yaml")
                  if d["kind"] == "NetworkPolicy" and d["metadata"]["name"] == "envoy-models"]
    documents.append(("envoy-gateway-system", gateway))
    (local,) = [d for d in load(RENDERED / "gateway-local.yaml")
                if d["kind"] == "NetworkPolicy" and d["metadata"]["name"] == "envoy-models"]
    if local["spec"]["ingress"] != []:
        failures.append("FAIL: the gateway without a token check takes cluster clients")
    SUBJECTS += ["mongodb-backup"]

# Peers must be bounded: allows() does not see rules without peers or ports.
for namespace, document in documents:
    name = f"{namespace}/{document['metadata']['name']}"
    if document["kind"] != "NetworkPolicy":
        continue
    for direction, key in (("ingress", "from"), ("egress", "to")):
        if namespace in ("keycloak", "postgres") and direction == "egress":
            continue
        for rule in document["spec"].get(direction) or []:
            peers = rule.get(key)
            if not peers or not rule.get("ports") or any(
                    not peer or set(peer) - {"namespaceSelector", "podSelector"} or not all(peer.values())
                    for peer in peers):
                failures.append(f"FAIL: {name}: unbounded {direction} rule {rule}")

base.policies = lambda: ((n, d["spec"]) for n, d in documents if d["kind"] == "NetworkPolicy")


def check(subject, direction, got, want):
    for peer, port in sorted(want - got):
        failures.append(f"FAIL: {subject} {direction} {peer}:{port}: denied, expected allowed")
    for peer, port in sorted(got - want):
        failures.append(f"FAIL: {subject} {direction} {peer}:{port}: allowed, expected denied")


for subject in SUBJECTS:
    namespace, labels = PODS[subject]
    selecting = [d["spec"] for n, d in documents
                 if d["kind"] == "NetworkPolicy" and n == namespace and base.selects(d["spec"]["podSelector"], labels)]
    if not any(sorted(spec["policyTypes"]) == ["Egress", "Ingress"] for spec in selecting):
        failures.append(f"FAIL: {subject}: no policy restricts both directions")
    check(subject, "egress to", {(peer, port) for peer, (n, p) in PODS.items() for port in PORTS
                                 if base.allows(namespace, labels, "egress", n, p, port)},
          {(server, port) for client, server, port in FLOWS if client == subject})
    check(subject, "ingress from", {(peer, port) for peer, (n, p) in PODS.items() for port in PORTS
                                    if base.allows(namespace, labels, "ingress", n, p, port)},
          {(client, port) for client, server, port in FLOWS if server == subject})

# Shared servers: only the clients of this stage; Prometheus and other namespaces have their own rules and tests.
for subject in ["keycloak"] + (["gateway"] if RENDERED else []):
    namespace, labels = PODS[subject]
    check(subject, "ingress from", {(peer, port) for peer, (n, p) in PODS.items() for port in PORTS
                                    if peer != "prometheus" and base.allows(namespace, labels, "ingress", n, p, port)},
          {(client, port) for client, server, port in FLOWS if server == subject})

# The addresses in the configuration are the ones the rules open.
chat = yaml.safe_load((ROOT / "apps/librechat/config.yaml").read_text(encoding="utf-8"))["librechat"]
values = yaml.safe_load((ROOT / "apps/librechat/chart/values.yaml").read_text(encoding="utf-8"))
addresses = [server["url"] for server in chat["mcpServers"].values()] + [values["gatewayUrl"]]
for address in addresses:
    url = urllib.parse.urlsplit(address)
    service, namespace = url.hostname.split(".")[:2]
    server = "gateway" if (service, namespace) == ("models", "envoy-gateway-system") else service
    if PODS.get(server, ("",))[0] != namespace or ("librechat", server, url.port) not in FLOWS:
        failures.append(f"FAIL: the chat calls {address}, which the rules do not open")

part = "rendered charts" if RENDERED else "plain manifests"
print("\n".join(failures) if failures else f"PASS: assistant network rules ({part})")
sys.exit(1 if failures else 0)
PY

python3 -B "$work/directions.py" "$root"

command -v helm >/dev/null || { echo "FAIL: helm is not installed, the gateway and backup directions are not checked" >&2; exit 1; }
helm template librechat "$root/apps/librechat/chart" -n librechat \
  -f "$root/apps/librechat/config.yaml" -f "$root/apps/librechat/assistants.yaml" >"$work/librechat.yaml"
helm template backup "$root/platform/data/backup" -n backup --set mongodb.enabled=true >"$work/backup.yaml"
helm template gateway "$root/apps/gateway/chart" -n envoy-gateway-system -f "$root/apps/gateway/routes.yaml" >"$work/gateway.yaml"
helm template gateway "$root/apps/gateway/chart" -n envoy-gateway-system \
  -f "$root/apps/gateway/chart/values-local.yaml" -f "$root/apps/gateway/routes.yaml" >"$work/gateway-local.yaml"
python3 -B "$work/directions.py" "$root" "$work"
