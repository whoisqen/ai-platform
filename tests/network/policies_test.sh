#!/usr/bin/env bash
# A model pod and a new service without rules reach neither the internet nor foreign services (003 US3); AIP_LIVE=1 probes a cluster.
set -euo pipefail

repo=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
# AIP_POLICY_ROOT points at another copy of platform/ and policies/, to prove the check can fail
root=${AIP_POLICY_ROOT:-$repo}

fail() {
  echo "FAIL: $*" >&2
  exit 1
}

mkdir -p "$repo/.local"
work=$(mktemp -d "$repo/.local/policies-test.XXXXXX")
suffix=$$-$RANDOM
model_pod=policy-test-model-$suffix
service_pod=policy-test-new-$suffix
service_ns=policy-test-$suffix
created_model=
created_ns=
cleanup() {
  [[ -z $created_model ]] || kubectl -n models delete pod "$model_pod" --ignore-not-found --wait=false >/dev/null ||
    echo "WARNING: delete pod models/$model_pod" >&2
  [[ -z $created_ns ]] || kubectl delete namespace "$service_ns" --wait=false >/dev/null ||
    echo "WARNING: delete namespace $service_ns" >&2
  rm -rf "${work:?}"
}
trap cleanup EXIT

image=docker.io/library/busybox:1.38.0-musl@sha256:d08c8fa1bd2ff48a2e28bab531d5076edf66eed42730a526557206210ebe529c
pod() { # name namespace label-name
  cat <<YAML
apiVersion: v1
kind: Pod
metadata:
  name: $1
  namespace: $2
  labels:
    app.kubernetes.io/name: $3
spec:
  restartPolicy: Never
  automountServiceAccountToken: false
  securityContext:
    runAsNonRoot: true
    runAsUser: 65534
    seccompProfile: {type: RuntimeDefault}
  containers:
    - name: probe
      image: $image
      command: [sleep, "900"]
      resources:
        requests: {cpu: 10m, memory: 8Mi}
        limits: {cpu: 100m, memory: 32Mi}
      securityContext:
        allowPrivilegeEscalation: false
        readOnlyRootFilesystem: true
        capabilities: {drop: [ALL]}
YAML
}
pod "$model_pod" models model-server >"$work/model.yaml"
pod "$service_pod" "$service_ns" new-service >"$work/service.yaml"

# the test pods themselves pass the pod rules of the cluster
for manifest in "$work"/{model,service}.yaml; do
  report=$(kyverno apply "$root"/policies/pods/*.yaml --resource "$manifest" 2>&1) || fail "a test pod breaks a pod policy: $report"
  grep -q '^pass: 3, fail: 0, warn: 0, error: 0, skip: 0' <<<"$report" || fail "not all pod policies passed a test pod: $report"
done
echo "PASS: the test pods meet the pod policies"

# Policies rendered by templates are not evaluated; the model chart adds no egress (make test-serving-network).
python3 -B - "$root" "$work" <<'PY'
import pathlib
import sys

import yaml

root, work = map(pathlib.Path, sys.argv[1:])
NS = "kubernetes.io/metadata.name"
CILIUM_NS = "io.kubernetes.pod.namespace"


def load(path):
    return [doc for doc in yaml.safe_load_all(path.read_text(encoding="utf-8")) if doc]


paths = sorted(root.glob("platform/*/*/network-policy.yaml")) + sorted(root.glob("policies/network/*.yaml"))
policies = [doc for path in paths for doc in load(path) if "NetworkPolicy" in doc["kind"]]


def matches(selector, labels):
    selector = selector or {}
    if set(selector) - {"matchLabels", "matchExpressions"}:
        sys.exit(f"FAIL: unsupported selector {selector}")
    for key, value in selector.get("matchLabels", {}).items():
        if labels.get(key.removeprefix("k8s:")) != value:
            return False
    for rule in selector.get("matchExpressions", []):
        key, operator = rule["key"].removeprefix("k8s:"), rule["operator"]
        if operator == "Exists":
            found = key in labels
        elif operator in ("In", "NotIn"):
            found = (labels.get(key) in rule["values"]) == (operator == "In")
        else:
            sys.exit(f"FAIL: unsupported operator {operator}")
        if not found:
            return False
    return True


# A pod is (namespace, labels); None is an address outside the cluster.
def cilium_labels(pod):
    return pod[1] | {CILIUM_NS: pod[0]}


def peer_matches(peer, other, namespace):
    if "ipBlock" in peer:
        return other is None
    if other is None:
        return False
    if "namespaceSelector" in peer:
        if not matches(peer["namespaceSelector"], {NS: other[0]}):
            return False
    elif namespace and other[0] != namespace:
        return False
    return matches(peer.get("podSelector"), other[1])


def cilium_rule(rule, other, port, direction):
    prefix = "to" if direction == "egress" else "from"
    if not rule:
        return False
    known = {prefix + "Endpoints", prefix + "Entities", prefix + "CIDR", prefix + "CIDRSet", prefix + "FQDNs", "toPorts"}
    if set(rule) - known:
        sys.exit(f"FAIL: unsupported Cilium rule {sorted(rule)}")
    ports = [entry["port"] for group in rule.get("toPorts", []) for entry in group.get("ports", [])]
    if ports and str(port) not in ports:
        return False
    if not set(rule) - {"toPorts"}:
        return True
    entities = set(rule.get(prefix + "Entities", []))
    if "all" in entities or ("cluster" in entities and other) or ("world" in entities and not other):
        return True
    if other is None:
        return bool({prefix + "CIDR", prefix + "CIDRSet", prefix + "FQDNs"} & set(rule))
    return any(matches(peer, cilium_labels(other)) for peer in rule.get(prefix + "Endpoints", []))


# A policy without a namespace may land anywhere: its rules may allow, but it never counts as closing a pod.
def allows(subject, other, port, direction):
    if subject is None:
        return True
    enforced = granted = False
    for policy in policies:
        spec, namespace = policy["spec"], policy["metadata"].get("namespace")
        if namespace and namespace != subject[0]:
            continue
        if policy["kind"] == "NetworkPolicy":
            if direction.capitalize() not in spec["policyTypes"] or not matches(spec["podSelector"], subject[1]):
                continue
            enforced |= bool(namespace) or policy["kind"] == "CiliumClusterwideNetworkPolicy"
            for rule in spec.get(direction) or []:
                ports = [entry.get("port") for entry in rule.get("ports", [])]
                if ports and port not in ports:
                    continue
                peers = rule.get("to" if direction == "egress" else "from")
                granted |= not peers or any(peer_matches(p, other, namespace) for p in peers)
        else:
            if direction not in spec or not matches(spec["endpointSelector"], cilium_labels(subject)):
                continue
            enforced |= bool(namespace) or policy["kind"] == "CiliumClusterwideNetworkPolicy"
            granted |= any(cilium_rule(rule, other, port, direction) for rule in spec[direction])
    return granted or not enforced


def test_pod(name):
    meta = load(work / f"{name}.yaml")[0]["metadata"]
    return meta["namespace"], meta["labels"]


model, new = test_pod("model"), test_pod("service")
databases = {
    "keycloak-db:5432": (("postgres", {"cnpg.io/cluster": "keycloak-db"}), 5432),
    "qdrant:6333": (("qdrant", {"app.kubernetes.io/name": "qdrant"}), 6333),
    "neo4j:7474": (("neo4j", {"app.kubernetes.io/name": "neo4j"}), 7474),
}
foreign = databases | {
    "keycloak:8080": (("keycloak", {"app.kubernetes.io/name": "keycloak"}), 8080),
    "prometheus:9090": (("monitoring", {"app.kubernetes.io/name": "prometheus"}), 9090),
    "internet:443": (None, 443),
    "internet:80": (None, 80),
}
failures = []
# both ends must be closed: the sender may not leave and a service in the cluster may not admit
for name, pod in (("model pod", model), ("new service", new)):
    for target, (peer, port) in foreign.items():
        if allows(pod, peer, port, "egress"):
            failures.append(f"open egress: {name} -> {target}")
        if peer and allows(peer, pod, port, "ingress"):
            failures.append(f"open ingress: {name} -> {target}")
# controls: the evaluator does see the directions that are allowed
keycloak = ("keycloak", {"app.kubernetes.io/name": "keycloak"})
search = ("mcp", {"app.kubernetes.io/name": "mcp-search"})
database, port = databases["keycloak-db:5432"]
if not (allows(keycloak, database, port, "egress") and allows(database, keycloak, port, "ingress")):
    failures.append("blocked: keycloak -> keycloak-db:5432")
if not allows(databases["qdrant:6333"][0], search, 6333, "ingress"):
    failures.append("blocked: mcp-search -> qdrant:6333")

for failure in failures:
    print(f"FAIL: {failure}", file=sys.stderr)
if failures:
    sys.exit(1)
print(f"PASS: {2 * len(foreign)} forbidden directions and the allowed controls (offline)")
PY

if [[ ${AIP_LIVE:-} != 1 ]]; then
  echo "NOT CHECKED: enforcement needs AIP_LIVE=1 and a cluster"
  exit 0
fi

[[ -n ${KUBECONFIG:-} ]] || fail "set KUBECONFIG of the local cluster"
[[ $(kubectl config current-context) == *@ai-platform-* ]] || fail "KUBECONFIG does not point to an ai-platform cluster"
kubectl get ciliumclusterwidenetworkpolicy default-deny >/dev/null || fail "policies/network/default-deny.yaml is not applied"

kubectl create namespace "$service_ns" >/dev/null
created_ns=1
kubectl create -f "$work/service.yaml" >/dev/null
kubectl create -f "$work/model.yaml" >/dev/null
created_model=1
kubectl -n models wait --for=condition=Ready "pod/$model_pod" --timeout=180s >/dev/null
kubectl -n "$service_ns" wait --for=condition=Ready "pod/$service_pod" --timeout=180s >/dev/null

# the answer comes from inside the pod, so that a failed exec cannot pass for a blocked connection
blocked() { # namespace pod address port
  local answer
  # shellcheck disable=SC2016 # expanded by the shell in the pod
  answer=$(kubectl -n "$1" exec "$2" -- sh -c 'if nc -z -w 5 "$1" "$2" >/dev/null 2>&1; then echo open; else echo blocked; fi' probe "$3" "$4") ||
    fail "cannot run a probe in $1/$2"
  [[ $answer == blocked ]]
}
# the probe tool works inside the pod, otherwise every "blocked" below would be empty
for target in "models $model_pod" "$service_ns $service_pod"; do
  read -r ns name <<<"$target"
  kubectl -n "$ns" exec "$name" -- sh -c 'nc -l -p 8080 >/dev/null & sleep 1; nc -z -w 5 127.0.0.1 8080' ||
    fail "nc does not work in $ns/$name"
done

# pod addresses, so that a blocked DNS lookup cannot pass for a blocked connection
checked=0
while read -r ns selector port required; do
  address=$(kubectl -n "$ns" get pods -l "$selector" --field-selector=status.phase=Running -o jsonpath='{.items[*].status.podIP}')
  address=${address%% *}
  if [[ -z $address ]]; then
    [[ $required == no ]] || fail "no running pod $selector in $ns"
    echo "NOT CHECKED: no running pod $selector in $ns"
    continue
  fi
  blocked models "$model_pod" "$address" "$port" || fail "open: model pod -> $ns $selector:$port"
  blocked "$service_ns" "$service_pod" "$address" "$port" || fail "open: new service -> $ns $selector:$port"
  checked=$((checked + 1))
done <<'TARGETS'
postgres cnpg.io/cluster=keycloak-db 5432 yes
keycloak app.kubernetes.io/name=keycloak 8080 yes
monitoring app.kubernetes.io/name=prometheus 9090 yes
qdrant app.kubernetes.io/name=qdrant 6333 no
neo4j app.kubernetes.io/name=neo4j 7474 no
TARGETS

# a public resolver by address; the host must reach it, or a block proves nothing
internet=${AIP_INTERNET_ADDRESS:-1.1.1.1}
timeout 10 bash -c 'exec 3<>"/dev/tcp/$1/443"' _ "$internet" || fail "this host cannot reach $internet:443"
blocked models "$model_pod" "$internet" 443 || fail "open: model pod -> internet"
blocked "$service_ns" "$service_pod" "$internet" 443 || fail "open: new service -> internet"
echo "PASS: the internet and $checked foreign services are blocked on the cluster"
