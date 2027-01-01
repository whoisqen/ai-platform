# Fake GPU

Imitates the card of the shared pool in clusters without a GPU (005 T002, US3). Namespace and release: `fake-gpu`.

## What it runs

Two components of [run-ai/fake-gpu-operator](https://github.com/run-ai/fake-gpu-operator) 0.2.1, with images pinned by digest:

- `status-updater` watches nodes labelled `run.ai/simulated-gpu-node-pool`, writes their topology and labels them for the device plugin.
- `device-plugin` advertises `nvidia.com/gpu` on those nodes.

The templates are our own, adapted from the upstream chart. Its chart is not used as a dependency because it always renders a placeholder `Deployment` with the untagged-by-digest image `ubuntu:22.04`, which `policies/images/public-images.yaml` refuses.

## Shared card

The pool `shared` has four devices for one 96 GiB card. The fake plugin has no time-slicing, so one share of [gpu-operator](../gpu-operator/README.md) is one imitated device. Memory is not isolated or enforced.

```bash
kubectl label node <node> run.ai/simulated-gpu-node-pool=shared
```

## Not built yet

- No Argo CD application in `clusters/`, so `make local` does not install it.
- The privileged device plugin with `hostPath` volumes is rejected by `policies/pods/`: a cluster that enforces them needs an exception for this namespace.

## Verification

Without a cluster: `make test-fake-gpu`.

Live: the CI job `fake-gpu` in `.github/workflows/checks.yml` installed the chart on a throwaway Talos-in-Docker cluster (1 control plane, 1 worker, default CNI) and passed `tests/serving/gpu_sharing_test.sh`. Both components started, the labelled node advertised 4 GPUs, four models were placed, and a second Qwen replica and a fifth pod stayed `Pending`.

On Talos the namespace needs the label `pod-security.kubernetes.io/enforce=privileged`.

Not verified: `NetworkPolicy` enforcement (the job uses the default flannel), the `policies/pods/` exception and installation by Argo CD.
