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

## Pod policies

The operator copies the CPU and memory limits of `values.yaml` to the pods it creates. Privileges, root and host paths are excepted by `policies/exceptions/prod/gpu-operator.yaml`, each for one service account and its image repositories. The upgrade hook job and the Node Feature Discovery prune job are off: Argo CD applies the CRDs.

## Network

Everything is denied, then DNS and the API server are open. `dcgm-exporter` accepts Prometheus and the Datadog node agent on port 9400.

## Autoscaler

`talos/prod` sets `nvidia.com/device-plugin.config: shared` on the general pool (005 T037). The autoscaler configuration of the shared pool (kept outside this repository) sets `template.gpus: 1`, `template.gpuShares: 4` and the same label.

The `local` profiles use the simulated GPU of 005 T002, not this chart.

## Security

The operands run privileged and as root on GPU nodes: they manage devices of the host. The operator has cluster-wide rights from the chart.

## Verification

Without a cluster (downloads the chart): `make test-gpu-operator` and `python3 -B policies/exceptions/tests/prod_render_test.py`.
