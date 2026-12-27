#!/usr/bin/env bash
# Run: mise exec -- bash tests/cluster/local_test.sh (needs Docker; AIP_TEST_KEEP=1 keeps the cluster)
set -euo pipefail

repo=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
export PROFILE=${PROFILE:-local}
export AIP_CLUSTER=${AIP_CLUSTER:-ai-platform-test}
export AIP_CACHE=${AIP_CACHE:-ai-platform-test}
export AIP_DIR=${AIP_DIR:-$repo/.local/$AIP_CLUSTER}
export KUBECONFIG=$AIP_DIR/kubeconfig
export TALOSCONFIG=$AIP_DIR/talosconfig
ns=aip-cluster-test
busybox=docker.io/library/busybox:1.37@sha256:5b0da975d434fb4475a57a353c505122dffbe8b066b7414a3a4391e20bc41028
logdir=$AIP_DIR.test-logs
keep_volume=$AIP_CACHE-git

fail() { echo "FAIL: $*" >&2; exit 1; }
ok() { echo "ok: $*"; }

containers() { docker ps -aq --filter "label=talos.cluster.name=$AIP_CLUSTER" | sort; }
cache_containers() { docker ps -aq --filter "label=ai-platform.cache=$AIP_CACHE" | sort; }
cache_volumes() { docker volume ls -q --filter "label=ai-platform.cache=$AIP_CACHE" | sort; }
home_sums() { sha256sum "$HOME/.kube/config" "$HOME/.talos/config" 2>/dev/null || true; }

cleanup() {
  status=$?
  if [[ -n ${up_pid:-} ]] && kill -0 "$up_pid" 2>/dev/null; then kill -TERM -- "-$up_pid" 2>/dev/null || true; fi
  if [[ ${AIP_TEST_KEEP:-0} != 1 && -x $repo/scripts/local/purge.sh ]]; then
    "$repo/scripts/local/purge.sh" >"$logdir/cleanup.log" 2>&1 || echo "cleanup failed, see $logdir/cleanup.log" >&2
  fi
  exit "$status"
}

for script in up down purge; do
  [[ -x $repo/scripts/local/$script.sh ]] || fail "scripts/local/$script.sh is missing"
done
[[ -z $(containers) ]] || fail "cluster $AIP_CLUSTER already exists"
mkdir -p "$logdir"
trap cleanup EXIT
home_before=$(home_sums)
workers=$(sed -n 's/^# aip:workers=//p' "$repo/talos/$PROFILE/cluster.yaml")
nodes=$((workers + 1))
expected_caches=0
if grep -qx '# aip:mirrors=true' "$repo/talos/$PROFILE/cluster.yaml"; then expected_caches=4; fi

# interrupted run: stop after the nodes exist, then resume
setsid "$repo/scripts/local/up.sh" >"$logdir/up-interrupted.log" 2>&1 &
up_pid=$!
until grep -q '^==> cilium' "$logdir/up-interrupted.log"; do
  kill -0 "$up_pid" 2>/dev/null || fail "up.sh exited before the cilium stage, see $logdir/up-interrupted.log"
  sleep 2
done
kill -TERM -- "-$up_pid"
wait "$up_pid" 2>/dev/null || true
up_pid=
before=$(containers)
[[ $(wc -l <<<"$before") -eq $nodes ]] || fail "expected $nodes node containers after interrupt"
"$repo/scripts/local/up.sh" 2>&1 | tee "$logdir/up-resume.log"
[[ $(containers) == "$before" ]] || fail "resume recreated node containers"
ok "interrupted run resumes without recreating nodes"

kubectl wait --for=condition=Ready nodes --all --timeout=300s
[[ $(kubectl get nodes --no-headers | awk '$2 == "Ready"' | wc -l) -eq $nodes ]] || fail "expected $nodes Ready nodes"
ok "$nodes nodes Ready"
[[ $(kubectl -n kube-system get ds kube-proxy --ignore-not-found -o name) == "" ]] || fail "kube-proxy is deployed"
kubectl -n kube-system rollout status ds/cilium --timeout=300s
default_class=$(kubectl get storageclass -o jsonpath='{range .items[?(@.metadata.annotations.storageclass\.kubernetes\.io/is-default-class=="true")]}{.metadata.name}{end}')
[[ $default_class == local-path ]] || fail "local-path is not the default StorageClass"
ok "cilium running, no kube-proxy, default StorageClass"

kubectl create namespace "$ns"
pod() { # name node command [claim]
  local volume=""
  [[ -z ${4:-} ]] || volume="
  volumes: [{name: data, persistentVolumeClaim: {claimName: $4}}]"
  local mounts="[]"
  [[ -z ${4:-} ]] || mounts="[{name: data, mountPath: /data}]"
  local placement=""
  [[ -z $2 ]] || placement="nodeName: $2"
  kubectl -n "$ns" apply -f - <<EOF
apiVersion: v1
kind: Pod
metadata: {name: $1}
spec:
  $placement
  restartPolicy: Never
  securityContext: {runAsNonRoot: true, runAsUser: 65534, fsGroup: 65534, seccompProfile: {type: RuntimeDefault}}
  containers:
    - name: main
      image: $busybox
      command: ["sh", "-c", "$3"]
      resources: {requests: {cpu: 10m, memory: 16Mi}, limits: {memory: 32Mi}}
      securityContext: {allowPrivilegeEscalation: false, capabilities: {drop: [ALL]}}
      volumeMounts: $mounts$volume
  tolerations: [{operator: Exists}]
EOF
}
succeeded() {
  kubectl -n "$ns" wait --for=jsonpath='{.status.phase}'=Succeeded "pod/$1" --timeout=240s ||
    { kubectl -n "$ns" describe "pod/$1"; kubectl -n "$ns" logs "$1" || true; fail "pod $1 did not succeed"; }
}

i=0
for node in $(kubectl get nodes -o name); do
  i=$((i + 1))
  pod "dns-$i" "${node#node/}" "nslookup kubernetes.default.svc.cluster.local && nslookup ghcr.io"
  succeeded "dns-$i"
done
ok "cluster and external DNS work from every node"

kubectl -n "$ns" apply -f - <<EOF
apiVersion: v1
kind: PersistentVolumeClaim
metadata: {name: data}
spec:
  accessModes: [ReadWriteOnce]
  resources: {requests: {storage: 64Mi}}
EOF
pod writer "" "echo persisted >/data/file" data
succeeded writer
pod reader "" "grep -qx persisted /data/file" data
succeeded reader
ok "PVC gets a disk and keeps data"
kubectl delete namespace "$ns" --timeout=180s

# down removes cluster resources and keeps caches, purge removes the rest
docker volume create --label "ai-platform.cache=$AIP_CACHE" "$keep_volume" >/dev/null
node_volumes=$(for c in $(containers); do docker inspect "$c" --format '{{range .Mounts}}{{if eq .Type "volume"}}{{.Name}}{{"\n"}}{{end}}{{end}}'; done | sed '/^$/d' | sort)
caches=$(cache_volumes)
[[ $(grep -c -- "-cache-" <<<"$caches") -eq $expected_caches ]] || fail "expected $expected_caches registry cache volumes, got: $caches"
"$repo/scripts/local/down.sh" 2>&1 | tee "$logdir/down.log"
[[ -z $(containers) ]] || fail "node containers remain after down"
[[ -z $(cache_containers) ]] || fail "cache containers remain after down"
[[ -z $(docker network ls -q --filter "name=^$AIP_CLUSTER\$") ]] || fail "network remains after down"
for volume in $node_volumes; do
  ! docker volume inspect "$volume" >/dev/null 2>&1 || fail "node volume $volume remains after down"
done
[[ $(cache_volumes) == "$caches" ]] || fail "down changed the cache volumes"
ok "down removes containers, network and node volumes and keeps caches"

"$repo/scripts/local/purge.sh" 2>&1 | tee "$logdir/purge.log"
[[ -z $(cache_volumes) ]] || fail "cache volumes remain after purge"
[[ ! -e $AIP_DIR ]] || fail "$AIP_DIR remains after purge"
ok "purge removes caches and local state"

[[ $(home_sums) == "$home_before" ]] || fail "files in \$HOME were changed"
ok "kube and talos configs in the home directory are untouched"
echo "PASS"
