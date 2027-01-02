#!/usr/bin/env bash
# End-to-end local demo: GitOps state, drift revert, HTTPS answer, autoscaling and alert; needs a running local cluster.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/../.."

cluster=${AIP_CLUSTER:-ai-platform-local}
export KUBECONFIG=${AIP_DIR:-$PWD/.local/$cluster}/kubeconfig
load_workers=${DEMO_LOAD_WORKERS:-12}

fail() {
  echo "FAIL: $*" >&2
  exit 1
}
step() { echo "==> [${SECONDS}s] $*"; }

[[ -s $KUBECONFIG ]] || fail "no kubeconfig at $KUBECONFIG: run make local first"
[[ $(kubectl config current-context) == *@ai-platform-* ]] || fail "the kubeconfig does not point to an ai-platform cluster"

mkdir -p .local
work=$(mktemp -d "$PWD/.local/demo-test.XXXXXX")
load_pids=()
stop_load() {
  local pid
  touch "$work/stop"
  for pid in "${load_pids[@]}"; do wait "$pid" 2>/dev/null || true; done
  load_pids=()
}
cleanup() {
  stop_load
  rm -rf "$work"
}
trap cleanup EXIT

until_ok() { # seconds description command...
  local deadline=$((SECONDS + ${DEMO_TIMEOUT:-$1})) what=$2
  shift 2
  until "$@"; do
    ((SECONDS < deadline)) || fail "$what"
    sleep 5
  done
}
state() {
  kubectl -n argocd get application "$1" -o jsonpath='{.status.sync.status}/{.status.health.status}' 2>/dev/null
}
synced() { [[ $(state "$1") == Synced/Healthy ]]; }
desired() { kubectl -n "$1" get deployment "$2" -o jsonpath='{.spec.replicas}'; }
available() { kubectl -n "$1" get deployment "$2" -o jsonpath='{.status.availableReplicas}'; }
replicas_are() { [[ $(desired "$1" "$2") == "$3" && $(available "$1" "$2") == "$3" ]]; }
scaled_out() {
  local count
  count=$(available models local-simulator)
  ((${count:-0} > 1))
}
# state of the queue alert as Prometheus reports it: firing, pending or inactive
alert_state() {
  kubectl -n monitoring exec deployment/prometheus -- wget -qO- http://127.0.0.1:9090/api/v1/alerts |
    python3 -I -c '
import json, sys
states = {a["state"] for a in json.load(sys.stdin)["data"]["alerts"] if a["labels"]["alertname"] == "model.waiting"}
print("firing" if "firing" in states else "pending" if states else "inactive")'
}
alert_is() { [[ $(alert_state) == "$1" ]]; }

step "Argo CD applications are Synced and Healthy"
for app in root clusters/local/apps/*.yaml; do
  app=$(basename "$app" .yaml)
  until_ok 1800 "$app is not Synced/Healthy: $(state "$app" || true)" synced "$app"
  echo "$app: $(state "$app")"
done

step "a manual change is reverted"
kubectl -n example scale deployment/example --replicas=3
until_ok 300 "the manual replica change was not reverted" replicas_are example example 1
echo "example: replicas back to $(desired example example)"

step "HTTPS request through the gateway"
port=$(docker port "$cluster-controlplane-1" 8443/tcp | head -n 1)
port=${port##*:}
kubectl -n ingress get secret local-ca -o jsonpath='{.data.ca\.crt}' | base64 -d >"$work/ca.crt"
chat() { # model max-tokens
  curl -sS --fail-with-body --max-time 600 --cacert "$work/ca.crt" --connect-to "chat.localhost:8443:127.0.0.1:$port" \
    https://chat.localhost:8443/v1/chat/completions -H 'Content-Type: application/json' \
    -d "{\"model\":\"$1\",\"max_tokens\":$2,\"messages\":[{\"role\":\"user\",\"content\":\"Say hello\"}]}"
}
answers() { chat "$1" 32 >"$work/answer-$1.json" 2>"$work/answer-$1.err"; }
for model in local-simulator local-chat; do
  : >"$work/answer-$model.json"
  : >"$work/answer-$model.err"
  until_ok 600 "$model does not answer through 127.0.0.1:$port" answers "$model"
  python3 -I - "$work/answer-$model.json" "$model" <<'PY'
import json, sys

body = json.load(open(sys.argv[1]))
assert body["model"] == sys.argv[2], f"answered by {body['model']!r}, expected {sys.argv[2]!r}"
text = body["choices"][0]["message"]["content"]
assert text.strip(), f"empty answer: {body}"
print(f"model={body['model']} answer={text.strip()[:80]!r}")
PY
done

step "autoscaling 1 -> N under load and the queue alert"
until_ok 600 "local-simulator does not start from 1 replica" replicas_are models local-simulator 1
until_ok 300 "the queue alert is already active" alert_is inactive
load() {
  while [[ ! -e $work/stop ]]; do chat local-simulator 16 >/dev/null 2>&1 || sleep 1; done
}
for _ in $(seq "$load_workers"); do
  load &
  load_pids+=($!)
done
until_ok 420 "local-simulator was not scaled above 1 replica" scaled_out
echo "local-simulator: $(available models local-simulator) replicas available under load"
until_ok 300 "the queue alert did not fire" alert_is firing
echo "alert model.waiting: firing"

step "load removed: the alert resolves and replicas return to 1"
stop_load
until_ok 420 "the queue alert did not resolve" alert_is inactive
echo "alert model.waiting: resolved"
until_ok 900 "local-simulator did not return to 1 replica" replicas_are models local-simulator 1
echo "local-simulator: back to 1 replica"

echo "PASS: local demo"
