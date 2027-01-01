#!/usr/bin/env bash
# Allowed and forbidden directions of the scaling services (006 T005); AIP_LIVE=1 also probes a live cluster.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/../.."

fail() {
  echo "FAIL: $*" >&2
  exit 1
}

python3 -B - <<'PY'
import sys

import yaml

sys.path.insert(0, "tests/network")
from default_deny_test import allows

NAME = "app.kubernetes.io/name"
OPERATOR = ("keda", {"app": "keda-operator"})
APISERVER = ("keda", {"app": "keda-operator-metrics-apiserver"})
PROMETHEUS = ("monitoring", {NAME: "prometheus"})
SIMULATOR = ("models", {NAME: "model-server", "app.kubernetes.io/instance": "local-simulator"})

for source, target, port in ((OPERATOR, PROMETHEUS, 9090), (PROMETHEUS, OPERATOR, 8080), (APISERVER, OPERATOR, 9666)):
    name = f"{source[0]}/{next(iter(source[1].values()))} -> {target[0]}/{next(iter(target[1].values()))}:{port}"
    assert allows(*source, "egress", *target, port), f"{name}: egress is closed"
    assert allows(*target, "ingress", *source, port), f"{name}: ingress is closed"
    print(f"PASS: allowed {name}")
# the ingress end is rendered by serving/chart and checked below
assert allows(*PROMETHEUS, "egress", *SIMULATOR, 8000), "prometheus cannot scrape the scaled replicas"
print("PASS: allowed monitoring/prometheus -> models/local-simulator:8000 egress")

assert not allows(*OPERATOR, "egress", *SIMULATOR, 8000), "keda reaches a model server"
assert not allows(*APISERVER, "egress", *PROMETHEUS, 9090), "the metrics apiserver reaches prometheus"
assert not allows(*PROMETHEUS, "ingress", "keda", {"app": "keda-admission-webhooks"}, 9090), "prometheus admits the webhooks"
assert not allows(*OPERATOR, "ingress", *SIMULATOR, 8080), "a model server reaches keda"
print("PASS: forbidden directions")

with open("platform/gpu/keda/network-policy.yaml", encoding="utf-8") as file:
    policies = [d for d in yaml.safe_load_all(file) if d]
assert {p["kind"] for p in policies} == {"NetworkPolicy"}, "keda: a policy of another kind can widen access"
for policy in policies:
    name, spec = policy["metadata"]["name"], policy["spec"]
    assert spec["policyTypes"] == ["Ingress", "Egress"], f"{name}: one direction is not restricted"
    for direction in ("ingress", "egress"):
        for rule in spec.get(direction) or []:
            ports = [p["port"] for p in rule.get("ports", [])]
            assert ports, f"{name}: a {direction} rule without ports"
            # only the API server has no selectable peer: it calls 6443 and 9443 and is called on 6443
            if not rule.get("from" if direction == "ingress" else "to"):
                assert ports in ([6443], [9443]), f"{name}: {direction} {ports} without a peer"
            assert not any("ipBlock" in peer for peer in rule.get("to", []) + rule.get("from", [])), f"{name}: address rule"
    print(f"PASS: {name} is restricted in both directions")
PY

if command -v helm >/dev/null; then
  rendered="$(helm template local-simulator serving/chart --namespace models \
    -f serving/catalog/local/local-simulator.yaml --set autoscaling.enabled=true --show-only templates/network-policy.yaml)"
  python3 -B -c '
import sys, yaml
spec = yaml.safe_load(sys.stdin)["spec"]
assert spec["egress"] == [], "the model server has egress"
(rule,) = spec["ingress"]
assert rule["ports"] == [{"port": 8000, "protocol": "TCP"}], "another port is open"
assert rule["from"] == [{
    "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "monitoring"}},
    "podSelector": {"matchLabels": {"app.kubernetes.io/name": "prometheus"}},
}], "a peer other than prometheus reaches the model server by default"
print("PASS: the scaled model server admits only prometheus and has no egress")
' <<<"$rendered"
else
  echo "SKIP: helm is not on PATH, the model server policy is not rendered"
fi

[[ ${AIP_LIVE:-} == 1 ]] || { echo "SKIP: live probes need AIP_LIVE=1"; exit 0; }

probe() { # url
  kubectl -n keda run "probe-$RANDOM" --rm -i --restart=Never --quiet \
    --image=docker.io/library/busybox:1.38.0-musl@sha256:d08c8fa1bd2ff48a2e28bab531d5076edf66eed42730a526557206210ebe529c \
    --overrides='{"spec":{"securityContext":{"runAsNonRoot":true,"runAsUser":65534,"seccompProfile":{"type":"RuntimeDefault"}}}}' \
    -- wget -q -T 5 -O /dev/null "$1"
}

# Ready means the operator has read the queue from Prometheus.
kubectl -n models wait --for=condition=Ready scaledobject/local-simulator --timeout=120s ||
  fail "allowed: keda does not read prometheus"
kubectl -n keda get deployment keda-operator >/dev/null || fail "keda is not running"
! probe http://prometheus.monitoring.svc:9090/-/healthy || fail "forbidden: an unlabelled pod of keda reaches prometheus"
! probe http://local-simulator-metrics.models.svc:8000/metrics || fail "forbidden: an unlabelled pod reaches a model server"
echo "PASS: live scaling network"
