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

helm template gateway "$root/apps/gateway/chart" -n envoy-gateway-system -f "$root/apps/gateway/routes.yaml" >"$work/gateway.yaml"
helm template gateway "$root/apps/gateway/chart" -n envoy-gateway-system \
  -f "$root/apps/gateway/chart/values-local.yaml" -f "$root/apps/gateway/routes.yaml" >"$work/gateway-local.yaml"
for name in local-chat local-simulator; do
  python3 - "$root/clusters/local/apps/$name.yaml" >"$work/$name.values" <<'PY'
import sys
import yaml
print(yaml.safe_dump(yaml.safe_load(open(sys.argv[1]))["spec"]["source"]["helm"]["valuesObject"]))
PY
  helm template "$name" "$root/serving/chart" -n models -f "$root/serving/catalog/local/$name.yaml" \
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

python3 -B - "$work" <<'PY'
import pathlib
import sys

import yaml

WORK = pathlib.Path(sys.argv[1])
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

# The only cluster callers of the gateway are the model test jobs (008 T003).
TESTS = [{"from": [{"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "model-tests"}},
                    "podSelector": {"matchLabels": {"ai-platform/job": "model-tests"}}}],
          "ports": [{"protocol": "TCP", "port": 8080}]}]

for file, backends in [("gateway.yaml", ["deepseek", "qwen-closed", "qwen-shared"]),
                       ("gateway-local.yaml", ["local-chat", "local-simulator"])]:
    policies = {d["metadata"]["name"]: d["spec"] for d in load(WORK / file) if d["kind"] == "NetworkPolicy"}
    spec = policies["envoy-models"]
    expect(f"gateway ingress other than the model tests ({file})", spec["ingress"] != TESTS, False)
    for backend in backends:
        labels = {"app.kubernetes.io/name": "model-server", "app.kubernetes.io/instance": backend}
        expect(f"gateway -> {backend} ({file})", allows(spec["egress"], "to", "models", labels, 8000, "envoy-gateway-system"), True)
        expect(f"gateway -> {backend}:9090 ({file})", allows(spec["egress"], "to", "models", labels, 9090, "envoy-gateway-system"), False)
    for namespace, labels, port in [("default", {}, 8000), ("models", {"app": "other"}, 8000), ("monitoring", {}, 9090)]:
        expect(f"gateway -> {namespace}:{port} ({file})", allows(spec["egress"], "to", namespace, labels, port, "envoy-gateway-system"), False)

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
