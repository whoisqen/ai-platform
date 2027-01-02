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
sys.path.insert(0, str(ROOT / "tests/network"))
from default_deny_test import exact_rules  # noqa: E402
ENVOY = ("envoy-gateway-system", {"gateway.envoyproxy.io/owning-gateway-name": "models"})
failures = []


def load(path):
    return [doc for doc in yaml.safe_load_all(path.read_text()) if doc]


def matches(selector, labels):
    if set(selector) != {"matchLabels"}:
        raise SystemExit(f"FAIL: unsupported selector {selector}")
    return all(labels.get(k) == v for k, v in selector["matchLabels"].items())


def network_policies(docs):
    return sorted((d["kind"], d["metadata"]["name"]) for d in docs if d["kind"].endswith("NetworkPolicy"))


def model_policy(docs):
    (policy,) = [d for d in docs if d["kind"].endswith("NetworkPolicy")]
    (deployment,) = [d for d in docs if d["kind"] == "Deployment"]
    labels = deployment["spec"]["template"]["metadata"]["labels"]
    spec = policy["spec"]
    if not matches(spec["podSelector"], labels) or sorted(spec["policyTypes"]) != ["Egress", "Ingress"]:
        raise SystemExit(f"FAIL: {policy['metadata']['name']}: the policy does not isolate its server")
    return spec, labels


def expect(what, got, want):
    if got != want:
        failures.append(f"FAIL: {what}: {'allowed' if got else 'denied'}, expected the opposite")




def opens(what, spec, direction, own, want):
    try:
        got = exact_rules(spec, direction, own)
    except ValueError as error:
        failures.append(f"FAIL: {what}: {error}")
        return
    for item in sorted(want - got, key=repr):
        failures.append(f"FAIL: {what} {direction} {item}: denied, expected allowed")
    for item in sorted(got - want, key=repr):
        failures.append(f"FAIL: {what} {direction} {item}: allowed, expected denied")


def to(namespace, port, protocol="TCP", **labels):
    return namespace, tuple(sorted(labels.items())), f"{port}/{protocol}"


FROM_GATEWAY = to("envoy-gateway-system", 8000, **ENVOY[1])
FROM_PROMETHEUS = to("monitoring", 8000, **{"app.kubernetes.io/name": "prometheus"})

for path in sorted(WORK.glob("model-*.yaml")):
    name = path.stem.removeprefix("model-")
    spec, _ = model_policy(load(path))
    values = yaml.safe_load((WORK / f"{name}.values").read_text())
    # The chart adds Prometheus when the replicas follow the request queue.
    scraped = {FROM_PROMETHEUS} if values.get("autoscaling", {}).get("enabled") else set()
    opens(name, spec, "ingress", "models", {FROM_GATEWAY} | scraped)
    opens(name, spec, "egress", "models", set())

for path in sorted(WORK.glob("closed-*.yaml")):
    name = path.stem.removeprefix("closed-")
    spec, _ = model_policy(load(path))
    opens(f"{name} before an application allows it", spec, "ingress", "models", set())
    opens(name, spec, "egress", "models", set())

OWNER = "gateway.envoyproxy.io/owning-gateway-name"
OWN = "envoy-gateway-system"


def policies(docs):
    return {d["metadata"]["name"]: d["spec"] for d in docs if d["kind"] == "NetworkPolicy"}


def server(name):
    return to("models", 8000, **{"app.kubernetes.io/name": "model-server", "app.kubernetes.io/instance": name})


DNS = {to("kube-system", 53, protocol, **{"k8s-app": "kube-dns"}) for protocol in ("TCP", "UDP")}
CONTROLLER = {to(OWN, 18000, **{"control-plane": "envoy-gateway"})}
KEYCLOAK = {to("keycloak", 8080, **{"app.kubernetes.io/name": "keycloak"})}
CACHE_PORTS = range(8081, 8086)
CACHE = {to(OWN, port, **{OWNER: "models-cache"}) for port in CACHE_PORTS}

# The model test jobs may always connect (008 T003); the chat only with the token check (007 T004).
TESTS = {to("model-tests", 8080, **{"ai-platform/job": "model-tests"})}
CHAT = {to("librechat", 8080, **{"app.kubernetes.io/name": "librechat"})}

prod = DNS | CONTROLLER | KEYCLOAK | {server(n) for n in ("deepseek", "qwen-closed", "qwen-shared")}
for file, want in [("gateway.yaml", prod),
                   ("gateway-local.yaml", DNS | CONTROLLER | {server("local-chat"), server("local-simulator")}),
                   ("gateway-cache.yaml", prod | CACHE)]:
    docs = load(WORK / file)
    names = [("NetworkPolicy", "envoy-models")]
    if file == "gateway-local.yaml":
        names.append(("CiliumNetworkPolicy", "envoy-models-ingress"))
    if file == "gateway-cache.yaml":
        names.append(("NetworkPolicy", "envoy-models-cache"))
    expect(f"{file} renders other network policies", network_policies(docs) != sorted(names), False)
    spec = policies(docs)["envoy-models"]
    opens(f"gateway ({file})", spec, "ingress", OWN, TESTS if file == "gateway-local.yaml" else TESTS | CHAT)
    opens(f"gateway ({file})", spec, "egress", OWN, want)

# Both other ends of the gateway egress: the login service and the control plane.
keycloak = policies(load(ROOT / "platform/security/keycloak/network-policy.yaml"))["keycloak"]
# The file is compared field by field in assistants_test.sh; here only what the gateway namespace gets.
got = {item for item in exact_rules(keycloak, "ingress", "keycloak") if item[0] in (OWN, "*")}
expect("keycloak admits the gateway namespace otherwise than expected", got != {to(OWN, 8080, **ENVOY[1])}, False)
controller = policies(load(ROOT / "platform/network/agent-router/network-policy.yaml"))["envoy-gateway"]
opens("control plane", controller, "ingress", OWN,
      {to(OWN, 18000, **{"app.kubernetes.io/name": "envoy", "app.kubernetes.io/component": "proxy"})})

# Only the local profile lets the Cilium gateway in, and only on the listener port.
for file, want in [("gateway.yaml", []), ("gateway-local.yaml", [
        [{"fromEntities": ["ingress"], "toPorts": [{"ports": [{"port": "8080", "protocol": "TCP"}]}]}]])]:
    got = [d["spec"]["ingress"] for d in load(WORK / file) if d["kind"] == "CiliumNetworkPolicy"]
    expect(f"the Cilium gateway rule differs from the expected one ({file})", got != want, False)

# The cache gateway takes only the model gateway and reaches only its routers and one model.
cache = policies(load(WORK / "gateway-cache.yaml"))["envoy-models-cache"]
opens("cache gateway", cache, "ingress", OWN, {to(OWN, port, **{OWNER: "models"}) for port in CACHE_PORTS})
routers = {to("semantic-cache", 50051, **{"app.kubernetes.io/name": "semantic-router",
              "app.kubernetes.io/instance": f"semantic-cache-router-{d}"})
           for d in ("developers", "marketing", "product", "sales", "support")}
opens("cache gateway", cache, "egress", OWN, DNS | CONTROLLER | routers | {server("qwen-shared")})

# The canary admits the release test jobs and adds only the candidate.
docs = load(WORK / "canary.yaml")
expect("the canary application renders other policies",
       network_policies(docs) != [("NetworkPolicy", "envoy-models-canary")], False)
canary = policies(docs)["envoy-models-canary"]
opens("canary", canary, "ingress", OWN, TESTS)
opens("canary", canary, "egress", OWN, {server("local-simulator-next")})
tests = load(ROOT / "platform/automation/model-tests/network-policy.yaml")
opens("release test jobs", policies(tests)["model-tests"], "egress", "model-tests",
      {to(OWN, 8080, **ENVOY[1]), to("mcp", 8080, **{"app.kubernetes.io/name": "mcp-search"}),
       to("model-tests", 8000, **{"app.kubernetes.io/name": "model-judge"}),
       to("models", 8000, **{"app.kubernetes.io/name": "model-server"})})

weights = load(WORK / "weights.yaml")
(closed,) = [d["spec"] for d in weights if d["kind"] == "NetworkPolicy"]
expect("anything -> weight job", bool(closed.get("ingress")), False)
(egress,) = [d["spec"]["egress"] for d in weights if d["kind"] == "CiliumNetworkPolicy"]
for rule in egress:
    extra = set(rule) - {"toFQDNs", "toEndpoints", "toPorts"} or ("toFQDNs" in rule and "toEndpoints" in rule)
    extra = extra or any(set(p) - {"port", "protocol"} for g in rule.get("toPorts", []) for p in g["ports"])
    expect("weight job -> a field that widens a rule", bool(extra), False)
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
