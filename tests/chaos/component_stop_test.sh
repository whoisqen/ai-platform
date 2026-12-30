#!/usr/bin/env bash
# Stops one pod of a component while the workday load runs (009 US1.3); needs a running local cluster.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/../.."

fail() {
  echo "FAIL: $*" >&2
  exit 1
}

component=${COMPONENT:-gateway}
case $component in
  gateway)
    namespace=envoy-gateway-system
    selector=gateway.envoyproxy.io/owning-gateway-name=models
    ;;
  model)
    [[ -n ${MODEL:-} ]] || fail "COMPONENT=model needs MODEL, the catalog entry name"
    namespace=models
    selector=app.kubernetes.io/name=model-server,app.kubernetes.io/instance=$MODEL
    ;;
  *) fail "unknown COMPONENT $component: gateway or model" ;;
esac

command -v jq >/dev/null || fail "jq is not on PATH; run through mise"
export KUBECONFIG=${AIP_DIR:-$PWD/.local/${AIP_CLUSTER:-ai-platform-local}}/kubeconfig
[[ -s $KUBECONFIG ]] || fail "no kubeconfig at $KUBECONFIG: run make local first"
[[ $(kubectl config current-context) == *@ai-platform-* ]] || fail "the kubeconfig is not an ai-platform cluster"

export PHASES=${PHASES:-P1,P4}
export TIME_SCALE=${TIME_SCALE:-1}
# default: one minute into the phase after the five-minute ramp of P1
stop_after=${STOP_AFTER:-$(awk -v s="$TIME_SCALE" 'BEGIN { printf "%d", 360 * s }')}
recovery=${RECOVERY_SECONDS:-300}

# names of pods that are ready and not being deleted
ready_pods() {
  kubectl -n "$namespace" get pods -l "$selector" -o json |
    jq -r '.items[] | select(.metadata.deletionTimestamp == null)
      | select(any(.status.conditions[]?; .type == "Ready" and .status == "True")) | .metadata.name'
}

mapfile -t before < <(ready_pods)
((${#before[@]} >= 2)) ||
  fail "$component needs at least 2 ready pods to lose one, found ${#before[@]}"
victim=${before[0]}

# job control gives the load its own process group, so cleanup stops k6 too
set -m
load_pid=
cleanup() {
  if [[ -n $load_pid ]]; then kill -- "-$load_pid" 2>/dev/null || true; fi
}
trap cleanup EXIT

"${LOAD_CMD:-tests/load/run.sh}" &
load_pid=$!

sleep "$stop_after"
kill -0 "$load_pid" 2>/dev/null || fail "the load ended before the pod was stopped"
echo "==> stopping pod $victim of $component under load"
kubectl -n "$namespace" delete pod "$victim" --wait=false

recovered() {
  local now pod
  mapfile -t now < <(ready_pods)
  ((${#now[@]} >= ${#before[@]})) || return 1
  for pod in "${now[@]}"; do [[ $pod != "$victim" ]] || return 1; done
}
deadline=$((SECONDS + recovery))
until recovered; do
  ((SECONDS < deadline)) || fail "$component did not recover its ${#before[@]} ready pods in ${recovery}s"
  sleep 1
done
echo "==> $component has ${#before[@]} ready pods again"

status=0
wait "$load_pid" || status=$?
load_pid=
((status == 0)) || fail "the load criteria were not met with one pod stopped (exit $status)"
echo "PASS: $component keeps serving while one pod is stopped"
