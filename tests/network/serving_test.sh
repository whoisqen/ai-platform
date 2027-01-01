#!/usr/bin/env bash
# Allowed and denied network directions of the model servers, the gateway and the weight job (005 T003).
# Offline by default; AIP_LIVE=1 also probes the current cluster (needs the local profile with local-simulator).
set -euo pipefail

root=$(cd "$(dirname "$0")/../.." && pwd)
work=$(mktemp -d)
probes=()
cleanup() {
  for probe in "${probes[@]:-}"; do
    [ -z "$probe" ] || kubectl delete pod "${probe#*/}" -n "${probe%/*}" --ignore-not-found --wait=false >/dev/null
  done
  rm -rf "$work"
}
trap cleanup EXIT

gateway() {
  helm template gateway "$root/apps/gateway/chart" -n envoy-gateway-system -f "$root/apps/gateway/routes.yaml" "$@"
}
gateway >"$work/gateway.yaml"
gateway -f "$root/apps/gateway/chart/values-local.yaml" >"$work/gateway-local.yaml"
gateway --set semanticCache.enabled=true >"$work/gateway-cache.yaml"
gateway -f "$root/apps/gateway/chart/values-local.yaml" -f "$root/apps/gateway/canary.yaml" >"$work/canary.yaml"
# Each model as its application installs it: catalog record plus the values that name its clients.
for application in local/local-chat local/local-simulator local/local-simulator-next prod/deepseek prod/qwen-closed prod/qwen-shared; do
  profile=${application%/*}
  name=${application#*/}
  python3 - "$root/clusters/$profile/apps/$name.yaml" >"$work/$name.values" <<'PY'
import sys
import yaml
print(yaml.safe_dump(yaml.safe_load(open(sys.argv[1]))["spec"]["source"]["helm"]["valuesObject"]))
PY
  helm template "$name" "$root/serving/chart" -n models -f "$root/serving/catalog/$profile/$name.yaml" \
    -f "$work/$name.values" >"$work/model-$name.yaml"
done
# Without an application that allows a peer, a prod record must accept nothing.
for record in "$root"/serving/catalog/prod/*.yaml; do
  name=$(basename "$record" .yaml)
  helm template "$name" "$root/serving/chart" -n models -f "$record" >"$work/closed-$name.yaml"
done
sums="$(printf 'a%.0s' {1..64})  model.safetensors"
printf '%s\n' "$sums" >"$work/sums"
helm template weights "$root/serving/weights" -n models -f "$root/serving/catalog/prod/qwen-shared.yaml" \
  --set "sha256=$(sha256sum "$work/sums" | cut -d' ' -f1)" --set-file "sums=$work/sums" >"$work/weights.yaml"

python3 -B - "$work" "$root" <<'PY'
import pathlib
import sys

import yaml

WORK = pathlib.Path(sys.argv[1])
ROOT = pathlib.Path(sys.argv[2])
ENVOY = ("envoy-gateway-system", {"gateway.envoyproxy.io/owning-gateway-name": "models"})
failures = []


def load(path):
    return [doc for doc in yaml.safe_load_all(path.read_text()) if doc]


def matches(selector, labels):
    if set(selector) - {"matchLabels"}:
        raise SystemExit(f"FAIL: unsupported selector {selector}")
    return all(labels.get(k) == v for k, v in selector.get("matchLabels", {}).items())


def peer_matches(peer, namespace, labels, own_namespace):
    if set(peer) - {"namespaceSelector", "podSelector"}:
        return True  # an ipBlock or an unknown peer counts as open
    if "namespaceSelector" in peer:
        if not matches(peer["namespaceSelector"], {"kubernetes.io/metadata.name": namespace}):
            return False
    elif namespace != own_namespace:
        return False
    return matches(peer.get("podSelector", {}), labels)


def allows(rules, key, namespace, labels, port, own_namespace):
    for rule in rules:
        ports = [p.get("port") for p in rule.get("ports", [])]
        if ports and port not in ports:
            continue
        peers = rule.get(key, [])
        if not peers or any(peer_matches(p, namespace, labels, own_namespace) for p in peers):
            return True
    return False


def model_policy(docs):
    (policy,) = [d for d in docs if d["kind"] == "NetworkPolicy"]
    (deployment,) = [d for d in docs if d["kind"] == "Deployment"]
    labels = deployment["spec"]["template"]["metadata"]["labels"]
    spec = policy["spec"]
    if not matches(spec["podSelector"], labels) or sorted(spec["policyTypes"]) != ["Egress", "Ingress"]:
        raise SystemExit(f"FAIL: {policy['metadata']['name']}: the policy does not isolate its server")
    return spec, labels


def expect(what, got, want):
    if got != want:
        failures.append(f"FAIL: {what}: {'allowed' if got else 'denied'}, expected the opposite")


OUTSIDERS = [("models", {"app.kubernetes.io/name": "model-server"}), ("default", {}),
             ("envoy-gateway-system", {"control-plane": "envoy-gateway"}), ("default", ENVOY[1])]

for path in sorted(WORK.glob("model-*.yaml")):
    name = path.stem.removeprefix("model-")
    spec, _ = model_policy(load(path))
    ingress = spec.get("ingress", [])
    expect(f"gateway -> {name}:8000", allows(ingress, "from", *ENVOY, 8000, "models"), True)
    for namespace, labels in OUTSIDERS:
        expect(f"{namespace} {labels} -> {name}:8000", allows(ingress, "from", namespace, labels, 8000, "models"), False)
    expect(f"{name} -> anything", bool(spec.get("egress")), False)

for path in sorted(WORK.glob("closed-*.yaml")):
    name = path.stem.removeprefix("closed-")
    spec, _ = model_policy(load(path))
    for namespace, labels in [ENVOY, *OUTSIDERS]:
        expect(f"{namespace} -> {name} before an application allows it",
               allows(spec.get("ingress", []), "from", namespace, labels, 8000, "models"), False)
    expect(f"{name} -> anything", bool(spec.get("egress")), False)

OWNER = "gateway.envoyproxy.io/owning-gateway-name"
OWN = "envoy-gateway-system"


def policies(docs):
    return {d["metadata"]["name"]: d["spec"] for d in docs if d["kind"] == "NetworkPolicy"}


def destinations(spec):
    """Every (namespace, pod labels, port) an egress list opens; a rule without peers or ports is refused."""
    found = set()
    for rule in spec["egress"]:
        for peer in rule["to"]:
            if set(peer) - {"namespaceSelector", "podSelector"}:
                raise SystemExit(f"FAIL: unsupported egress peer {peer}")
            selector = peer.get("namespaceSelector")
            namespace = selector["matchLabels"]["kubernetes.io/metadata.name"] if selector else OWN
            labels = tuple(sorted(peer["podSelector"]["matchLabels"].items()))
            found |= {(namespace, labels, port["port"]) for port in rule["ports"]}
    return found


def to(namespace, port, **labels):
    return namespace, tuple(sorted(labels.items())), port


def server(name):
    return "models", (("app.kubernetes.io/instance", name), ("app.kubernetes.io/name", "model-server")), 8000


def exactly(what, got, want):
    for item in sorted(want - got):
        failures.append(f"FAIL: {what} -> {item}: denied, expected allowed")
    for item in sorted(got - want):
        failures.append(f"FAIL: {what} -> {item}: allowed, expected denied")


DNS = {to("kube-system", 53, **{"k8s-app": "kube-dns"})}
CONTROLLER = {to(OWN, 18000, **{"control-plane": "envoy-gateway"})}
KEYCLOAK = {to("keycloak", 8080, **{"app.kubernetes.io/name": "keycloak"})}
CACHE_PORTS = range(8081, 8086)
CACHE = {to(OWN, port, **{OWNER: "models-cache"}) for port in CACHE_PORTS}

# With the token check only the chat may connect; without it no cluster pod may.
CHAT = [{"from": [{"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "librechat"}},
                   "podSelector": {"matchLabels": {"app.kubernetes.io/name": "librechat"}}}],
         "ports": [{"protocol": "TCP", "port": 8080}]}]

prod = DNS | CONTROLLER | KEYCLOAK | {server(n) for n in ("deepseek", "qwen-closed", "qwen-shared")}
for file, want in [("gateway.yaml", prod),
                   ("gateway-local.yaml", DNS | CONTROLLER | {server("local-chat"), server("local-simulator")}),
                   ("gateway-cache.yaml", prod | CACHE)]:
    spec = policies(load(WORK / file))["envoy-models"]
    expect(f"gateway ingress differs from its clients ({file})",
           spec["ingress"] != ([] if file == "gateway-local.yaml" else CHAT), False)
    exactly(f"gateway ({file})", destinations(spec), want)
    expect(f"semantic cache gateway exists ({file})", "envoy-models-cache" in policies(load(WORK / file)),
           file == "gateway-cache.yaml")

# Both other ends of the gateway egress: the login service and the control plane.
sys.path.insert(0, str(ROOT / "tests/network"))
from default_deny_test import allows as platform_allows  # noqa: E402

KEYCLOAK_POD = ("keycloak", {"app.kubernetes.io/name": "keycloak"}, "ingress")
expect("gateway -> keycloak ingress", platform_allows(*KEYCLOAK_POD, *ENVOY, 8080), True)
expect("another pod of the gateway namespace -> keycloak", platform_allows(*KEYCLOAK_POD, OWN, {}, 8080), False)
controller = policies(load(ROOT / "platform/network/agent-router/network-policy.yaml"))["envoy-gateway"]["ingress"]
proxy = {"app.kubernetes.io/name": "envoy", "app.kubernetes.io/component": "proxy", **ENVOY[1]}
expect("gateway -> control plane ingress", allows(controller, "from", OWN, proxy, 18000, OWN), True)
expect("a model server -> control plane",
       allows(controller, "from", "models", {"app.kubernetes.io/name": "model-server"}, 18000, OWN), False)

# Only the local profile lets the Cilium gateway in, and only on the listener port.
for file, want in [("gateway.yaml", []), ("gateway-local.yaml", [
        [{"fromEntities": ["ingress"], "toPorts": [{"ports": [{"port": "8080", "protocol": "TCP"}]}]}]])]:
    got = [d["spec"]["ingress"] for d in load(WORK / file) if d["kind"] == "CiliumNetworkPolicy"]
    expect(f"the Cilium gateway rule differs from the expected one ({file})", got != want, False)

# The cache gateway takes only the model gateway and reaches only its routers and one model.
cache = policies(load(WORK / "gateway-cache.yaml"))["envoy-models-cache"]
for port in CACHE_PORTS:
    expect(f"gateway -> cache:{port}", allows(cache["ingress"], "from", *ENVOY, port, OWN), True)
    for namespace, labels in [("default", ENVOY[1]), (OWN, {}), ("librechat", {"app.kubernetes.io/name": "librechat"})]:
        expect(f"{namespace} {labels} -> cache:{port}", allows(cache["ingress"], "from", namespace, labels, port, OWN), False)
routers = {to("semantic-cache", 50051, **{"app.kubernetes.io/name": "semantic-router",
              "app.kubernetes.io/instance": f"semantic-cache-router-{d}"})
           for d in ("developers", "marketing", "product", "sales", "support")}
exactly("cache gateway", destinations(cache), DNS | CONTROLLER | routers | {server("qwen-shared")})

# The canary admits the release test jobs and adds only the candidate.
canary = policies(load(WORK / "canary.yaml"))
expect("the canary application renders other policies", sorted(canary) != ["envoy-models-canary"], False)
expect("canary ingress differs from the release test jobs on 8080", canary["envoy-models-canary"]["ingress"] != [{
    "from": [{"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "model-tests"}},
              "podSelector": {"matchLabels": {"ai-platform/job": "model-tests"}}}],
    "ports": [{"protocol": "TCP", "port": 8080}]}], False)
exactly("canary", destinations(canary["envoy-models-canary"]), {server("local-simulator-next")})
tests = load(ROOT / "platform/automation/model-tests/network-policy.yaml")
expect("release test jobs -> gateway egress",
       allows(policies(tests)["model-tests"]["egress"], "to", *ENVOY, 8080, "model-tests"), True)

weights = load(WORK / "weights.yaml")
(closed,) = [d["spec"] for d in weights if d["kind"] == "NetworkPolicy"]
expect("anything -> weight job", bool(closed.get("ingress")), False)
(egress,) = [d["spec"]["egress"] for d in weights if d["kind"] == "CiliumNetworkPolicy"]
for rule in egress:
    ports = sorted({p["port"] for group in rule.get("toPorts", []) for p in group["ports"]})
    if "toFQDNs" in rule:
        hosts = [next(iter(host.values())) for host in rule["toFQDNs"]]
        expect("weight job -> a host outside the model source", any(not h.endswith(("huggingface.co", ".hf.co")) for h in hosts), False)
        expect(f"weight job -> ports {ports}", ports != ["443"], False)
    else:
        dns = [e["matchLabels"].get("k8s:k8s-app") for e in rule.get("toEndpoints", [])]
        expect("weight job -> a destination other than DNS and the source", dns != ["kube-dns"] or ports != ["53"], False)

print("\n".join(failures) if failures else "PASS: serving network rules (offline)")
sys.exit(1 if failures else 0)
PY

if [ "${AIP_LIVE:-}" != 1 ]; then
  echo "SKIP: live probes (AIP_LIVE=1)"
  exit 0
fi

image=$(python3 -c 'import sys,yaml; print(yaml.safe_load(open(sys.argv[1]))["images"]["weightsCheck"])' "$root/serving/chart/values.yaml")
# probe <namespace> <name> <labels>: exit status 0 means the model server answered
probe() {
  probes+=("$1/$2")
  kubectl run "$2" -n "$1" --image="$image" --labels="$3" --restart=Never --overrides='{"spec":{"automountServiceAccountToken":false,
    "securityContext":{"runAsNonRoot":true,"runAsUser":65534,"seccompProfile":{"type":"RuntimeDefault"}},
    "containers":[{"name":"'"$2"'","image":"'"$image"'","command":["wget","-q","-T","5","-O","/dev/null",
    "http://local-simulator.models.svc.cluster.local:8000/health"],
    "resources":{"requests":{"cpu":"10m","memory":"8Mi"},"limits":{"cpu":"100m","memory":"32Mi"}},
    "securityContext":{"allowPrivilegeEscalation":false,"readOnlyRootFilesystem":true,"capabilities":{"drop":["ALL"]}}}]}}' >/dev/null
  local phase=
  for _ in $(seq 1 60); do
    phase=$(kubectl get pod "$2" -n "$1" -o 'jsonpath={.status.phase}')
    case $phase in Succeeded) return 0 ;; Failed) return 1 ;; esac
    sleep 2
  done
  echo "FAIL: probe $1/$2 did not finish (phase $phase)" >&2
  exit 1
}

# The gateway labels also select the probe into envoy-models, whose egress allows DNS and the servers.
probe envoy-gateway-system "serving-allowed-$$" gateway.envoyproxy.io/owning-gateway-name=models ||
  { echo "FAIL: gateway -> local-simulator is denied" >&2; exit 1; }
if probe default "serving-denied-$$" app=serving-probe; then
  echo "FAIL: default -> local-simulator is allowed" >&2
  exit 1
fi
echo "PASS: serving network rules (live)"
