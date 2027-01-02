#!/usr/bin/env bash
# Allowed and denied network directions of the chat, MCP servers, audit collector and indexer (007 T004).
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


NS = "kubernetes.io/metadata.name"


def pod(namespace, name):
    return namespace, ((NAME, name),)


PODS = {
    "librechat": pod("librechat", "librechat"),
    "model-tests": ("model-tests", (("ai-platform/job", "model-tests"),)),
    "mongodb": pod("librechat", "librechat-mongodb"),
    "mongodb-backup": pod("backup", "mongodb-backup"),
    "indexer": pod("indexer", "indexer"),
    "mcp-search": pod("mcp", "mcp-search"),
    "mcp-graph": pod("mcp", "mcp-graph"),
    "mcp-calc": pod("mcp", "mcp-calc"),
    "mcp-actions": pod("mcp", "mcp-actions"),
    "mcp-infra": pod("mcp", "mcp-infra"),
    "mcp-audit": pod("mcp", "mcp-audit"),
    "qdrant": pod("qdrant", "qdrant"),
    "neo4j": pod("neo4j", "neo4j"),
    "semantic-router": pod("semantic-cache", "semantic-router"),
    "keycloak": pod("keycloak", "keycloak"),
    "gateway": ("envoy-gateway-system", ((OWNER, "models"),)),
    "controller": ("envoy-gateway-system", (("control-plane", "envoy-gateway"),)),
    "dns": ("kube-system", (("k8s-app", "kube-dns"),)),
    "keycloak-db": ("postgres", (("cnpg.io/cluster", "keycloak-db"),)),
}
for model in ("deepseek", "qwen-closed", "qwen-shared"):
    PODS[model] = ("models", (("app.kubernetes.io/instance", model), (NAME, "model-server")))

# client, server, port
FLOWS = {
    ("librechat", "mongodb", "27017/TCP"),
    ("librechat", "keycloak", "8080/TCP"),
    ("librechat", "gateway", "8080/TCP"),
    ("librechat", "mcp-search", "8080/TCP"),
    ("librechat", "mcp-calc", "8080/TCP"),
    ("model-tests", "gateway", "8080/TCP"),
    ("model-tests", "mcp-search", "8080/TCP"),
    ("mongodb-backup", "mongodb", "27017/TCP"),
    ("gateway", "keycloak", "8080/TCP"),
    ("gateway", "controller", "18000/TCP"),
    ("gateway", "deepseek", "8000/TCP"),
    ("gateway", "qwen-closed", "8000/TCP"),
    ("gateway", "qwen-shared", "8000/TCP"),
    ("indexer", "qdrant", "6333/TCP"),
    ("indexer", "neo4j", "7474/TCP"),
    ("indexer", "semantic-router", "8080/TCP"),
    ("mcp-search", "qdrant", "6333/TCP"),
    ("mcp-search", "keycloak", "8080/TCP"),
    ("mcp-graph", "neo4j", "7474/TCP"),
    ("mcp-graph", "keycloak", "8080/TCP"),
    ("mcp-calc", "keycloak", "8080/TCP"),
    ("mcp-actions", "keycloak", "8080/TCP"),
    ("mcp-infra", "keycloak", "8080/TCP"),
    ("mcp-audit", "keycloak", "8080/TCP"),
    ("keycloak", "keycloak-db", "5432/TCP"),
}
FLOWS |= {(client, "dns", port) for port in ("53/TCP", "53/UDP") for client in
          ("librechat", "mongodb-backup", "indexer", "mcp-search", "mcp-graph", "mcp-calc", "mcp-actions", "mcp-infra",
           "mcp-audit", "gateway", "keycloak")}


def opened(component):
    """The exact ingress and egress of a component, both taken from FLOWS."""
    return ({(*PODS[client], port) for client, server, port in FLOWS if server == component},
            {(*PODS[server], port) for client, server, port in FLOWS if client == component})


def policy(component):
    return (PODS[component][1], *opened(component))


# Rules of keycloak and its database that belong to other stages.
KEYCLOAK = policy("keycloak")
KEYCLOAK[1].update({("argocd", None, "8080/TCP"), ("monitoring", None, "8080/TCP"),
                    (*pod("monitoring", "prometheus"), "9000/TCP")})
DATABASE = (PODS["keycloak-db"][1],
            {(*pod("postgres", "cloudnative-pg"), "8000/TCP"), (*pod("postgres", "cloudnative-pg"), "5432/TCP"),
             (*PODS["keycloak"], "5432/TCP"), (*pod("postgres", "postgres-backup"), "5432/TCP"),
             (*pod("monitoring", "prometheus"), "9187/TCP")},
            {(*PODS["dns"], "53/TCP"), (*PODS["dns"], "53/UDP"), ("*", None, "6443/TCP")})
LOGIN_PAGE = ("CiliumNetworkPolicy", "keycloak", "keycloak-gateway", {
    "endpointSelector": {"matchLabels": {NAME: "keycloak"}},
    "ingress": [{"fromEntities": ["ingress"], "toPorts": [{"ports": [{"port": "8080", "protocol": "TCP"}]}]}]})


def compare(source, documents, namespace, expected, others=()):
    """The policies of a source are exactly the expected ones, field by field."""
    found, extra = {}, []
    for document in documents:
        if not document["kind"].endswith("NetworkPolicy"):
            continue
        own = document["metadata"].get("namespace", namespace)
        name = document["metadata"]["name"]
        if document["kind"] == "NetworkPolicy" and (own, name) not in found:
            found[own, name] = document["spec"]
        else:
            extra.append((document["kind"], own, name, document.get("spec")))
    if extra != list(others):
        failures.append(f"FAIL: {source}: other policies {[e[:3] for e in extra]}, expected {[e[:3] for e in others]}"
                        " with exactly the expected rules")
    if set(found) != set(expected):
        failures.append(f"FAIL: {source}: policies {sorted(found)}, expected {sorted(expected)}")
    for key in sorted(set(found) & set(expected)):
        spec, (labels, ingress, egress) = found[key], expected[key]
        what = f"{source}: {key[0]}/{key[1]}"
        try:
            if set(spec) - {"podSelector", "policyTypes", "ingress", "egress"}:
                raise ValueError(f"unsupported fields {sorted(spec)}")
            if base.exact_labels(spec["podSelector"]) != labels:
                failures.append(f"FAIL: {what} selects {spec['podSelector']}")
            if sorted(spec["policyTypes"]) != ["Egress", "Ingress"]:
                failures.append(f"FAIL: {what} does not restrict both directions")
            for direction, word, want in (("ingress", "from", ingress), ("egress", "to", egress)):
                got = base.exact_rules(spec, direction, key[0])
                for item in sorted(want - got, key=repr):
                    failures.append(f"FAIL: {what} {direction} {word} {item}: denied, expected allowed")
                for item in sorted(got - want, key=repr):
                    failures.append(f"FAIL: {what} {direction} {word} {item}: allowed, expected denied")
        except ValueError as error:
            failures.append(f"FAIL: {what}: {error}")


CHAT = {("librechat", "librechat"): policy("librechat"), ("librechat", "librechat-mongodb"): policy("mongodb")}
MCP = {("mcp", name): policy(name) for name in
       ("mcp-search", "mcp-graph", "mcp-calc", "mcp-actions", "mcp-infra", "mcp-audit")}
FILES = [
    ("apps/librechat/chart/network-policy.yaml", "librechat", CHAT, ()),
    ("apps/mcp-servers/network-policy.yaml", "mcp", MCP, ()),
    ("apps/indexer/network-policy.yaml", "indexer", {("indexer", "indexer"): policy("indexer")}, ()),
    ("platform/data/qdrant/network-policy.yaml", "qdrant", {("qdrant", "qdrant"): policy("qdrant")}, ()),
    ("platform/data/neo4j/network-policy.yaml", "neo4j", {("neo4j", "neo4j"): policy("neo4j")}, ()),
    ("platform/security/keycloak/network-policy.yaml", "keycloak",
     {("keycloak", "keycloak"): KEYCLOAK, ("postgres", "keycloak-db"): DATABASE}, (LOGIN_PAGE,)),
]
for file, namespace, expected, others in FILES:
    if (ROOT / file).is_file():
        compare(file, load(ROOT / file), namespace, expected, others)
    else:
        failures.append(f"FAIL: {file} is missing")

if RENDERED:
    compare("chat chart", load(RENDERED / "librechat.yaml"), "librechat", CHAT)
    # openbao-backup selects other pods and has its own stage.
    compare("backup chart", [d for d in load(RENDERED / "backup.yaml") if d["metadata"]["name"] != "openbao-backup"],
            "backup", {("backup", "mongodb-backup"): policy("mongodb-backup")})
    gateway = ("envoy-gateway-system", "envoy-models")
    compare("gateway chart", load(RENDERED / "gateway.yaml"), gateway[0], {gateway: policy("gateway")})
    local = [d for d in load(RENDERED / "gateway-local.yaml") if d["kind"] == "NetworkPolicy"]
    if [base.exact_rules(d["spec"], "ingress", gateway[0]) for d in local] != [{(*PODS["model-tests"], "8080/TCP")}]:
        failures.append("FAIL: the gateway without a token check takes other cluster clients than the model tests")

# The addresses in the configuration are the ones the rules open.
chat = yaml.safe_load((ROOT / "apps/librechat/config.yaml").read_text(encoding="utf-8"))["librechat"]
values = yaml.safe_load((ROOT / "apps/librechat/chart/values.yaml").read_text(encoding="utf-8"))
addresses = [server["url"] for server in chat["mcpServers"].values()] + [values["gatewayUrl"]]
for address in addresses:
    url = urllib.parse.urlsplit(address)
    service, namespace = url.hostname.split(".")[:2]
    server = "gateway" if (service, namespace) == ("models", "envoy-gateway-system") else service
    if PODS.get(server, ("",))[0] != namespace or ("librechat", server, f"{url.port}/TCP") not in FLOWS:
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
