#!/usr/bin/env bash
# Allowed and forbidden directions of the scaling services (006 T005); AIP_STANDINS=1 enforces them, AIP_LIVE=1 probes installed KEDA.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/../.."

fail() {
  echo "FAIL: $*" >&2
  exit 1
}

python3 -B tests/network/scaling_flows.py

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
