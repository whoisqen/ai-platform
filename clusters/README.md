# Cluster profiles

A profile sets the number of nodes and the set of components. Profiles differ in values, not in copies of charts: `platform/` describes a service, `clusters/` decides in which profile it runs.

## State

`make local` (parameter `PROFILE`) creates the clusters of `local`, `local-lite` and `ci` from the configuration in `talos/local/` and `talos/ci/`.

Each profile has `root.yaml` and `apps/`, one Argo CD `Application` per service. The order is described in [waves.md](../platform/delivery/argocd/waves.md). `local/users.yaml` holds invented test users for `local`, not applied anywhere yet, with its test `local/users_test.py`. `gateway-admission` installs `policies/gateway/` (which accounts may set Lua and `EnvoyProxy` in the gateway).

| What | State |
| --- | --- |
| `local` | Checked on a live cluster with `make demo` ([runbook](../docs/runbooks/local.md#demo)); Keycloak is not part of the demo set |
| `local-lite` | `local` without the simulator; not run |
| `ci` | `local` without the CPU model; `scripts/ci/deploy.sh` installs only what changed; not run on a cluster |
| `prod` | Every service with a chart except `backup`; no cluster has been created |

`prod` applications read this repository on GitHub. Addresses, sizes and domains belong to the private repository `ai-platform-config`; the values here are placeholders. The `prod` StorageClass, the weights volume and the GPU models have not been checked.

Values that must stay private (domains, addresses, networks) come from a second source of the `prod` applications: a private repository, read after the public value files. This repository holds the placeholders and an [example of the private layout](prod/private-example/README.md). Until the placeholder repository address is replaced, those applications do not sync: see the [runbook](../docs/runbooks/private-values.md).

## Profiles

| Profile | Where | Nodes | Models |
| --- | --- | --- | --- |
| `local` | One computer without GPU or cloud | 3 Talos nodes in Docker | Small Qwen on CPU and the vLLM simulator |
| `local-lite` | The same, about 12 GB of free memory | 3 nodes, as `local` | Small Qwen |
| `ci` | GitHub runner | 1 | Simulator |
| `prod` | Nebius, eu-south1 | 3 system nodes, VPN and 4 GPU pools | The catalog in `serving/catalog/prod/` |

## Details

- `local`: Cilium networking. Prometheus, Grafana and Loki replace Datadog.
- `local-lite`: without Langfuse, ClickHouse and Neo4j. Whether the local model with images fits is not checked.
- `ci`: a temporary cluster. It has to fit a runner with 4 cores, 16 GB of memory and 14 GB of disk.
- `prod`: Prometheus together with Datadog.

Memory, disk and time measurements are in [docs/local-resources.md](../docs/local-resources.md). `local-lite` was not measured separately.

## Image policy exceptions

`clusters/<profile>/image-policies.yaml` holds what a profile adds to `policies/images/`: the temporary key of `ci`, the developer key and the local registry of `local`. `prod` and `local-lite` have no such file and reject all of it. Pod policy exceptions for system pods are in `clusters/<profile>/policies.yaml`.
