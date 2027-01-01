#!/usr/bin/env bash
# Four models on one imitated card and no second Qwen replica on it (005 T015, US3). Offline by default.
# AIP_LIVE=1 AIP_GPU_NODE=<node> also schedules the pods on a cluster that runs platform/gpu/fake-gpu.
set -euo pipefail

root=$(cd "$(dirname "$0")/../.." && pwd)
work=$(mktemp -d)
namespace=gpu-sharing-test-$$
node=
cleanup() {
  [ ! -f "$work/namespace" ] || kubectl delete namespace "$namespace" --wait=false >/dev/null
  [ -z "$node" ] || kubectl label node "$node" run.ai/simulated-gpu-node-pool- >/dev/null
  rm -rf "$work"
}
trap cleanup EXIT

# Embedding, reranker and speech models have no prod records yet (005 T008): their memory is an assumption.
for name in embed rerank whisper; do
  cat >"$work/$name.yaml" <<YAML
name: $name
model: example-$name
sourceRepo: example-org/example-$name
revision: "$(printf '0%.0s' {1..40})"
sha256: "$(printf '0%.0s' {1..64})"
engine: vllm
pool: shared
replicas: {min: 1, max: 1}
context: {window: 8000}
cache: {format: auto, offload: false}
gpu: {count: 1, memoryGiB: 6}
inputs: [$([ "$name" = whisper ] && echo audio || echo text)]
$([ "$name" != whisper ] || echo "limits: {audioMB: 25}")
YAML
done
cp "$root/serving/catalog/prod/qwen-shared.yaml" "$work/qwen-shared.yaml"
for name in qwen-shared embed rerank whisper; do
  helm template "$name" "$root/serving/chart" -n models -f "$work/$name.yaml" >"$work/render-$name.yaml"
done
helm template fake-gpu "$root/platform/gpu/fake-gpu" -n fake-gpu >"$work/fake-gpu.yaml"
image=$(python3 -c 'import sys,yaml; print(yaml.safe_load(open(sys.argv[1]))["images"]["weightsCheck"])' "$root/serving/chart/values.yaml")

# Writes the live pods: rendered labels, affinity and GPU requests, without images and weights.
python3 -B - "$work" "$image" <<'PY'
import copy
import pathlib
import sys

import yaml

WORK, IMAGE = pathlib.Path(sys.argv[1]), sys.argv[2]
NAMES = ["qwen-shared", "embed", "rerank", "whisper"]
failures, pods, memory, fraction = [], [], 0, 0.0

(topology,) = [d for d in yaml.safe_load_all((WORK / "fake-gpu.yaml").read_text())
               if d and d["kind"] == "ConfigMap" and d["metadata"]["name"] == "topology"]
pool = yaml.safe_load(topology["data"]["topology.yml"])["nodePools"]["shared"]

for name in NAMES:
    record = yaml.safe_load((WORK / f"{name}.yaml").read_text())
    (deployment,) = [d for d in yaml.safe_load_all((WORK / f"render-{name}.yaml").read_text()) if d and d["kind"] == "Deployment"]
    spec = deployment["spec"]["template"]["spec"]
    (server,) = spec["containers"]
    gpus = server["resources"]["limits"].get("nvidia.com/gpu")
    if gpus != 1:
        failures.append(f"{name}: requests {gpus} shares, expected 1")
    memory += record["gpu"]["memoryGiB"]
    args = server["args"]
    fraction += float(args[args.index("--gpu-memory-utilization") + 1])
    labels = deployment["spec"]["template"]["metadata"]["labels"]
    affinity = spec.get("affinity", {})
    if name == "qwen-shared":
        terms = affinity.get("podAntiAffinity", {}).get("requiredDuringSchedulingIgnoredDuringExecution", [])
        selectors = [t["labelSelector"].get("matchLabels", {}) for t in terms if t["topologyKey"] == "kubernetes.io/hostname"]
        if not any(selector and selector.items() <= labels.items() for selector in selectors):
            failures.append(f"{name}: a second replica may share the card: no required anti-affinity to its own labels per node")
    pods.append({
        "apiVersion": "v1", "kind": "Pod", "metadata": {"name": name, "labels": labels},
        "spec": {
            "affinity": affinity,
            "automountServiceAccountToken": False,
            "nodeSelector": {"run.ai/simulated-gpu-node-pool": "shared"},
            "securityContext": {"runAsNonRoot": True, "runAsUser": 65534, "seccompProfile": {"type": "RuntimeDefault"}},
            "containers": [{
                "name": "server", "image": IMAGE, "command": ["sleep", "3600"],
                "resources": {"requests": {"cpu": "10m", "memory": "8Mi"},
                              "limits": {"cpu": "100m", "memory": "32Mi", "nvidia.com/gpu": gpus}},
                "securityContext": {"allowPrivilegeEscalation": False, "readOnlyRootFilesystem": True,
                                    "capabilities": {"drop": ["ALL"]}},
            }],
        },
    })

if len(NAMES) > pool["gpuCount"]:
    failures.append(f"{len(NAMES)} models do not fit {pool['gpuCount']} shares")
if memory > 90:
    failures.append(f"the models need {memory} GiB, the card limit is 90 GiB")
if fraction > 1:
    failures.append(f"vLLM memory fractions add up to {fraction:.2f} of the card")
second = copy.deepcopy(pods[0])
second["metadata"]["name"] = "qwen-shared-second"
# The fifth pod has no labels and no affinity, so only the full card can keep it pending.
fifth = copy.deepcopy(pods[1])
fifth["metadata"] = {"name": "fifth"}
del fifth["spec"]["affinity"]
for filename, group in (("first", pods[:1]), ("second", [second]), ("others", pods[1:]), ("fifth", [fifth])):
    (WORK / f"{filename}.yaml").write_text(yaml.safe_dump_all(group))
print("\n".join(f"FAIL: {f}" for f in failures) if failures
      else f"PASS: four models fit one card and Qwen replicas repel each other (offline): {memory} GiB, fraction {fraction:.2f}")
sys.exit(1 if failures else 0)
PY

if [ "${AIP_LIVE:-}" != 1 ]; then
  echo "SKIP: live placement (AIP_LIVE=1 AIP_GPU_NODE=<node>)"
  exit 0
fi

: "${AIP_GPU_NODE:?set it to an unlabelled worker node of the test cluster}"
current=$(kubectl get node "$AIP_GPU_NODE" -o 'jsonpath={.metadata.labels.run\.ai/simulated-gpu-node-pool}')
[ -z "$current" ] || { echo "FAIL: $AIP_GPU_NODE already belongs to the pool $current" >&2; exit 1; }
kubectl label node "$AIP_GPU_NODE" run.ai/simulated-gpu-node-pool=shared >/dev/null
node=$AIP_GPU_NODE
# The device plugin image is pulled only after the node is labelled.
shares=
for _ in $(seq 1 150); do
  shares=$(kubectl get node "$node" -o 'jsonpath={.status.allocatable.nvidia\.com/gpu}')
  [ "$shares" = 4 ] && break
  sleep 2
done
if [ "$shares" != 4 ]; then
  echo "FAIL: $node advertises '${shares:-no}' GPUs, expected 4" >&2
  kubectl get daemonset,deployment,pod -n fake-gpu >&2 || true
  kubectl get events -n fake-gpu >&2 || true
  exit 1
fi

kubectl create namespace "$namespace" >/dev/null
touch "$work/namespace"
# A pod is refused until the namespace has its default ServiceAccount.
for _ in $(seq 1 30); do
  kubectl get serviceaccount -n "$namespace" default >/dev/null 2>&1 && break
  sleep 1
done

# Ready, not only scheduled: the kubelet can still refuse the device allocation.
place() {
  kubectl apply -n "$namespace" -f "$work/$1.yaml" >/dev/null
  if ! kubectl wait -n "$namespace" --for=condition=Ready --timeout=180s -f "$work/$1.yaml" >/dev/null; then
    echo "FAIL: pods of $1.yaml did not start" >&2
    kubectl get pods -n "$namespace" -o wide >&2 || true
    kubectl get events -n "$namespace" >&2 || true
    exit 1
  fi
}
# Passes only when the scheduler names the expected reason, not on any wait timeout.
expect_pending() {
  local pod=$1 reason=$2 message=
  kubectl apply -n "$namespace" -f "$work/$3.yaml" >/dev/null
  for _ in $(seq 1 30); do
    message=$(kubectl get pod -n "$namespace" "$pod" -o 'jsonpath={.status.conditions[?(@.type=="PodScheduled")].message}')
    case $message in *"$reason"*) return 0 ;; esac
    sleep 2
  done
  echo "FAIL: $pod is not pending because of '$reason': ${message:-no scheduler message}" >&2
  exit 1
}

place first
# Three shares are free here, so only the anti-affinity can hold the second replica.
expect_pending qwen-shared-second anti-affinity second
place others
expect_pending fifth 'Insufficient nvidia.com/gpu' fifth
echo "PASS: four models share the imitated card, a second Qwen replica does not (live)"
