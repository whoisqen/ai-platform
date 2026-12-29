# NVIDIA GPU Operator

Makes GPUs of Talos nodes schedulable and slices the card of the shared pool into four (005 T016, US3). Namespace and release: `gpu-operator`.

Chart `nvidia/gpu-operator` v26.7.3 with Node Feature Discovery v0.20.1. Images are pinned by digest. NVIDIA images come from `nvcr.io/nvidia/`, from which `policies/images/public-images.yaml` allows four repositories by exact name, for the whole cluster; Node Feature Discovery comes from `registry.k8s.io`.

## Talos

The driver and the container toolkit are system extensions ([talos/prod](../../../talos/prod/README.md)), so `driver` and `toolkit` are disabled and `hostPaths.driverInstallDir` is `/usr/local`, as in the Talos 1.14 NVIDIA GPU guide. MIG, vGPU, VFIO, sandbox and confidential computing components are disabled.

## Time-slicing

`device-plugin-config` has two configurations:

- `exclusive` (default): one pod per card. DeepSeek and every unlabelled node use it.
- `shared`: four slices per card, resource name stays `nvidia.com/gpu`. A node selects it with the label `nvidia.com/device-plugin.config: shared`.

Slices do not isolate memory; each model sets its own limit (`serving/catalog/`).

## Not built yet

- Nothing sets the label `nvidia.com/device-plugin.config` yet: `talos/prod/generate.sh` labels only `ai-platform/pool` and `ai-platform/gpu-type`. Until it is added, the shared pool is not sliced.
- The autoscaler configuration of the shared pool (kept outside this repository) must set `template.gpus: 1`, `template.gpuShares: 4` and the same label.
- There is no Argo CD application in `clusters/prod/`.
- The pods are rejected by `policies/pods/` (privileges and `hostPath`, missing limits, no `runAsNonRoot`): prod needs an exception for this namespace in `clusters/prod/policies.yaml`, which does not exist.
- Prometheus does not scrape `dcgm-exporter` yet; only its ingress is allowed here.
- The `local` profiles use the simulated GPU of 005 T002, not this chart.

## Security

The operands run privileged and as root on GPU nodes: they manage devices of the host. The operator has cluster-wide rights from the chart.

## Verification

Without a cluster (downloads the chart): `make test-gpu-operator`.

Not verified on real hardware: installation, the operator validator with Talos drivers, the `nvidia` runtime class, pod security labels, resource limits (chart defaults), network directions and time-slicing.
