#!/usr/bin/env bash
# Drift checks on the live local cluster; tests/gitops/drift_test.sh runs it with AIP_LIVE=1.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/../.."

fail() {
  echo "FAIL: $*" >&2
  exit 1
}

apps=clusters/local/apps
wait_seconds=${AIP_WAIT_SECONDS:-900}
hold_seconds=${AIP_HOLD_SECONDS:-60}
poll_seconds=${AIP_POLL_SECONDS:-5}
paused=autoscaling.keda.sh/paused-replicas

[[ -n ${KUBECONFIG:-} ]] || fail "set KUBECONFIG of the local cluster"
[[ $(kubectl config current-context) == *@ai-platform-* ]] || fail "KUBECONFIG does not point to an ai-platform cluster"

until_ok() { # seconds description command...
  local deadline=$((SECONDS + $1)) what=$2
  shift 2
  until "$@"; do
    ((SECONDS < deadline)) || fail "$what"
    sleep "$poll_seconds"
  done
}
state() {
  kubectl -n argocd get application "$1" -o jsonpath='{.status.sync.status}/{.status.health.status}' 2>/dev/null
}
is_ready() { [[ $(state "$1") == Synced/Healthy ]]; }
replicas_are() { # namespace deployment count
  [[ $(kubectl -n "$1" get deployment "$2" -o jsonpath='{.spec.replicas}') == "$3" ]]
}

for app in root "$apps"/*.yaml; do
  app=$(basename "$app" .yaml)
  until_ok "$wait_seconds" "$app: not Synced/Healthy, state $(state "$app" || true)" is_ready "$app"
done

# A manual change is reverted within 5 minutes (SC-002).
kubectl -n example scale deployment/example --replicas=3
until_ok 300 "the manual replica change was not reverted" replicas_are example example 1

# KEDA itself changes the replicas, pinned by its pause annotation, so the autoscaler cannot undo it during the check.
release() { kubectl -n models annotate scaledobject local-simulator "$paused-" >/dev/null; }
refreshed() {
  [[ -z $(kubectl -n argocd get application local-simulator -o jsonpath='{.metadata.annotations.argocd\.argoproj\.io/refresh}') ]]
}
sync_status() { kubectl -n argocd get application local-simulator -o jsonpath='{.status.sync.status}'; }

current=$(kubectl -n models get deployment local-simulator -o jsonpath='{.spec.replicas}')
target=$((current + 1))
trap release EXIT
kubectl -n models annotate scaledobject local-simulator "$paused=$target" --overwrite >/dev/null
until_ok "$wait_seconds" "KEDA did not scale local-simulator to $target" replicas_are models local-simulator "$target"
kubectl -n argocd annotate application local-simulator argocd.argoproj.io/refresh=hard --overwrite >/dev/null
until_ok "$wait_seconds" "Argo CD did not compare local-simulator again" refreshed
deadline=$((SECONDS + hold_seconds))
while :; do
  replicas_are models local-simulator "$target" || fail "Argo CD reverted the replicas of the autoscaler"
  status=$(sync_status)
  [[ $status == Synced ]] || fail "the replicas of the autoscaler count as drift: local-simulator is $status"
  ((SECONDS < deadline)) || break
  sleep "$poll_seconds"
done

echo "PASS: drift on the live cluster"
