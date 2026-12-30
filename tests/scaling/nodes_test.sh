#!/usr/bin/env bash
# Checks the Cluster Autoscaler chart without a cluster; AIP_LIVE=1 adds KWOK node scale-up, fallback and removal (006 T016).
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/../.."

fail() {
  echo "FAIL: $*" >&2
  exit 1
}

chart=platform/gpu/cluster-autoscaler
for file in "$chart"/{Chart.yaml,Chart.lock,values.yaml,values-local.yaml,values-prod.yaml,priorities.yaml,network-policy.yaml,README.md}; do
  [[ -f "$file" ]] || fail "$file: file is missing"
done

version=9.61.0
sha256=53a7e45c346626b9d0ff026f3aca9835b67f5abf95afbb9ef1318027ed528779
url=https://github.com/kubernetes/autoscaler/releases/download/cluster-autoscaler-chart-$version/cluster-autoscaler-$version.tgz
for file in Chart.yaml Chart.lock; do
  grep -Eq "^ *(- )?version: $version\$" "$chart/$file" || fail "$file: chart version is not $version"
done

mkdir -p .local
work="$(mktemp -d "$PWD/.local/nodes-test.XXXXXX")"
trap 'rm -rf "$work"' EXIT
cp -R "$chart" "$work/chart"
rm -rf "$work/chart/charts"
mkdir "$work/chart/charts"
curl -sSfL --retry 3 -o "$work/chart/charts/cluster-autoscaler-$version.tgz" "$url"
echo "$sha256  $work/chart/charts/cluster-autoscaler-$version.tgz" | sha256sum --check --quiet || fail "chart archive changed"

render() { # profile
  local args=(-f "$work/chart/values.yaml")
  [[ -f "$work/chart/values-$1.yaml" ]] && args+=(-f "$work/chart/values-$1.yaml")
  helm template cluster-autoscaler "$work/chart" --namespace cluster-autoscaler --kube-version 1.37.1 "${args[@]}" >"$work/$1.yaml"
  rm -rf "${work:?}/$1" && mkdir "$work/$1"
  awk -v dir="$work/$1" '/^---/ { n++; next } { print > (dir "/" n+0) }' "$work/$1.yaml"
}
docs() { # profile kind
  grep -lx "kind: $2" "$work/$1"/* || true
}
has() { # file pattern message
  grep -Eq -- "$2" "$1" || fail "$3: missing $2"
}
hasnt() { # file pattern message
  if grep -Eq -- "$2" "$1"; then fail "$3: unexpected $2"; fi
}

render local
render prod
render ci

# Profiles without their own values must not run an autoscaler.
[[ -z "$(docs ci Deployment)" ]] || fail "ci: renders a Deployment"

mapfile -t local_deployments < <(docs local Deployment)
mapfile -t prod_deployments < <(docs prod Deployment)
((${#local_deployments[@]} == 2)) || fail "local: expected autoscaler and KWOK controller, got ${#local_deployments[@]}"
((${#prod_deployments[@]} == 1)) || fail "prod: expected only the autoscaler, got ${#prod_deployments[@]}"
for doc in "${local_deployments[@]}" "${prod_deployments[@]}"; do
  for want in 'runAsNonRoot: true' 'readOnlyRootFilesystem: true' 'allowPrivilegeEscalation: false' \
    'type: RuntimeDefault' '- ALL$' 'requests:' 'limits:' \
    'image: "?registry\.k8s\.io/[a-z/-]+:v[0-9.]+@sha256:[0-9a-f]{64}"?$'; do
    has "$doc" "$want" "$(grep -m1 '^  name:' "$doc")"
  done
done

for profile in local prod; do
  autoscaler="$(grep -l 'image: "*registry.k8s.io/autoscaling/' "$work/$profile"/*)"
  for arg in '--expander=priority' '--max-node-provision-time=5m' '--scale-down-unneeded-time=10m' \
    '--scale-down-enabled=true'; do
    has "$autoscaler" "- $arg\$" "$profile autoscaler"
  done
  (($(grep -lx '  name: cluster-autoscaler-priority-expander' "$work/$profile"/* | wc -l) == 1)) ||
    fail "$profile: expected one priority ConfigMap"
  has "$work/$profile.yaml" '"\.\*-preemptible\$"' "$profile priorities"
done

# FR-004: a drained model server gets its 930 seconds, the autoscaler default is 600
for profile in local prod; do
  has "$work/$profile.yaml" '- --max-graceful-termination-sec=960$' "$profile autoscaler"
done

autoscaler="$(grep -l 'image: "*registry.k8s.io/autoscaling/' "$work/local"/*)"
has "$work/local.yaml" '--cloud-provider=kwok$' local
# simulated nodes have no CSINode object, and without this flag every autoscaler loop aborts
has "$work/local.yaml" '- --enable-csi-node-aware-scheduling=false$' local
hasnt "$work/prod.yaml" 'enable-csi-node-aware-scheduling' "prod: real nodes have CSINode"
# a registered node that never becomes ready counts as upcoming, so the fallback waits for this time
has "$work/local.yaml" '- --max-node-startup-time=5m$' local
for name in kwok-provider-config kwok-provider-templates; do
  (($(grep -lx "  name: $name" "$work/local"/* | wc -l) == 1)) || fail "local: expected one ConfigMap $name"
done
hasnt "$work/local.yaml" 'kind-control-plane' "local: sample templates of the upstream chart"
# without conditions a new node is schedulable for a while, and the pod is bound to a server that never starts
(($(grep -c 'conditions: \[{type: Ready, status: "False"' "$work/local.yaml") == 1)) || fail "local: the unavailable group is not NotReady"

has "$work/prod.yaml" '- --cloud-provider=externalgrpc$' prod
has "$work/prod.yaml" '- --cloud-config=/etc/cloud-config/cloud-config$' prod
has "$work/prod.yaml" 'address: nebius-autoscaler\.cluster-autoscaler\.svc:8086$' "prod cloud config"
for key in key cert cacert; do
  has "$work/prod.yaml" "^ +$key: /etc/autoscaler-tls/" "prod cloud config"
done
(($(docs prod Certificate | wc -l) == 3)) || fail "prod: expected CA, server and client certificates"
has "$work/prod.yaml" '- client auth$' "prod client certificate"
has "$work/prod.yaml" '- server auth$' "prod server certificate"
hasnt "$work/prod.yaml" 'kwok' "prod"
hasnt "$work/prod.yaml" '^kind: Secret$' "prod: secret in the chart"

for profile in local prod; do
  mapfile -t policies < <(docs "$profile" NetworkPolicy)
  ((${#policies[@]} > 0)) || fail "$profile: no NetworkPolicy"
done

for profile in local prod; do
  for doc in $(docs "$profile" Deployment); do
    echo ---
    cat "$doc"
  done >"$work/workloads-$profile.yaml"
  kyverno apply policies/images/public-images.yaml --resource "$work/workloads-$profile.yaml" >"$work/policy.log" 2>&1 ||
    fail "$profile: image rejected: $(cat "$work/policy.log")"
done

echo "PASS: cluster autoscaler chart"

if [[ ${AIP_LIVE:-} != 1 ]]; then
  echo "NOT CHECKED: node scale-up, fallback and removal need AIP_LIVE=1 and a cluster with the chart installed"
  exit 0
fi

[[ -n ${KUBECONFIG:-} ]] || fail "set KUBECONFIG of the local cluster"
[[ $(kubectl config current-context) == *@ai-platform-* ]] || fail "KUBECONFIG does not point to an ai-platform cluster"

namespace=nodes-test
cleanup_live() {
  kubectl delete namespace "$namespace" --ignore-not-found --wait=false >/dev/null 2>&1 || true
  rm -rf "$work"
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
