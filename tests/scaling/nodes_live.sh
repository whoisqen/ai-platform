#!/usr/bin/env bash
# KWOK node scale-up, fallback and removal on the cluster of KUBECONFIG (006 T016).
set -euo pipefail

fail() {
  echo "FAIL: $*" >&2
  exit 1
}

[[ -n ${KUBECONFIG:-} ]] || fail "set KUBECONFIG of the local cluster"
[[ $(kubectl config current-context) == *@ai-platform-* ]] || fail "KUBECONFIG does not point to an ai-platform cluster"

namespace=nodes-test
cleanup_live() {
  kubectl delete namespace "$namespace" --ignore-not-found --wait=false >/dev/null 2>&1 || true
}
trap cleanup_live EXIT
kubectl create namespace "$namespace" >/dev/null

until_ok() { # seconds description command...
  local deadline=$((SECONDS + $1)) what=$2
  shift 2
  until "$@"; do
    ((SECONDS < deadline)) || fail "$what"
    sleep 5
  done
}
nodes_in() { # node-group
  kubectl get nodes -l "ai-platform/node-group=$1" -o name
}
has_nodes() { [[ -n "$(nodes_in "$1")" ]]; }
no_nodes() { [[ -z "$(nodes_in "$1")" ]]; }
running_on() { # pod node-group
  local node
  node="$(kubectl -n "$namespace" get pod "$1" -o jsonpath='{.spec.nodeName} {.status.phase}')"
  [[ $node == *" Running" ]] && grep -qx "node/${node% *}" < <(nodes_in "$2")
}
gpu_pod() { # name pool
  kubectl -n "$namespace" apply -f - >/dev/null <<EOF
apiVersion: v1
kind: Pod
metadata: {name: $1}
spec:
  nodeSelector: {ai-platform/pool: $2}
  tolerations:
    - {key: kwok-provider, operator: Exists, effect: NoSchedule}
  terminationGracePeriodSeconds: 0
  containers:
    - name: hold
      image: docker.io/library/busybox:1.38.0-musl@sha256:d08c8fa1bd2ff48a2e28bab531d5076edf66eed42730a526557206210ebe529c
      command: [sleep, "3600"]
      resources:
        limits: {nvidia.com/gpu: "1"}
EOF
}

for group in shared-preemptible shared fallback-preemptible fallback; do
  no_nodes "$group" || fail "$group: nodes exist before the test"
done

# US3.1: a pending GPU pod gets a simulated node, temporary servers first.
start=$SECONDS
gpu_pod first shared
until_ok 180 "no node in shared-preemptible" has_nodes shared-preemptible
until_ok 180 "the pod is not running on shared-preemptible" running_on first shared-preemptible
no_nodes shared || fail "a regular server was ordered while temporary ones are available"
echo "PASS: scale-up after $((SECONDS - start))s"

# US3.3: temporary servers never become ready, so a regular one is ordered after 5 minutes.
start=$SECONDS
gpu_pod second fallback
until_ok 180 "no node in fallback-preemptible" has_nodes fallback-preemptible
until_ok 600 "no regular server after the provisioning timeout" has_nodes fallback
waited=$((SECONDS - start))
((waited >= 280)) || fail "a regular server was ordered after only ${waited}s"
until_ok 180 "the pod is not running on a regular server" running_on second fallback
until_ok 120 "the failed temporary server was not removed" no_nodes fallback-preemptible
echo "PASS: fallback to a regular server after ${waited}s"

# US3.2: an empty node is removed after 10 minutes, not earlier.
kubectl -n "$namespace" delete pod first second --wait=true >/dev/null
start=$SECONDS
until_ok 900 "the empty temporary node was not removed" no_nodes shared-preemptible
waited=$((SECONDS - start))
((waited >= 570)) || fail "an empty node was removed after only ${waited}s"
until_ok 600 "the empty regular node was not removed" no_nodes fallback
echo "PASS: empty nodes removed after ${waited}s"
