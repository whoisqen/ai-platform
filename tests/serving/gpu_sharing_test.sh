#!/usr/bin/env bash
# Four models on one imitated card (005 T015, US3). Offline by default.
# AIP_LIVE=1 AIP_GPU_NODE=<node> also schedules the four pods on a cluster that runs platform/gpu/fake-gpu.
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

# Writes pods.yaml: the four rendered servers with their GPU requests, without images and weights.
python3 -B - "$work" "$image" <<'PY'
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
    pods.append({
        "apiVersion": "v1", "kind": "Pod", "metadata": {"name": name, "labels": {"app": name}},
        "spec": {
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
(WORK / "pods.yaml").write_text(yaml.safe_dump_all(pods))
print("\n".join(f"FAIL: {f}" for f in failures) if failures
      else f"PASS: four models fit one card (offline): {memory} GiB, fraction {fraction:.2f}")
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
for _ in $(seq 1 60); do
  shares=$(kubectl get node "$node" -o 'jsonpath={.status.allocatable.nvidia\.com/gpu}')
  [ "$shares" = 4 ] && break
  sleep 2
done
[ "$shares" = 4 ] || { echo "FAIL: $node advertises '${shares:-no}' GPUs, expected 4" >&2; exit 1; }

kubectl create namespace "$namespace" >/dev/null
touch "$work/namespace"
kubectl apply -n "$namespace" -f "$work/pods.yaml" >/dev/null
kubectl wait -n "$namespace" --for=condition=PodScheduled --timeout=120s pod --all >/dev/null
# The card is full now, so one more copy of Qwen must stay pending.
python3 -c 'import sys,yaml; p=next(yaml.safe_load_all(open(sys.argv[1]))); p["metadata"]["name"]="qwen-shared-second"; print(yaml.safe_dump(p))' \
  "$work/pods.yaml" | kubectl apply -n "$namespace" -f - >/dev/null
if kubectl wait -n "$namespace" --for=condition=PodScheduled --timeout=20s pod/qwen-shared-second >/dev/null 2>&1; then
  echo "FAIL: a fifth pod was placed on the full card" >&2
  exit 1
fi
echo "PASS: four models share the imitated card (live)"
