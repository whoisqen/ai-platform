# Cluster Autoscaler

Adds a GPU node for a pending model replica and removes empty nodes (006 US3). Wrapper of the `cluster-autoscaler` chart 9.61.0 (autoscaler v1.37.0). Namespace: `cluster-autoscaler`.

## Profiles

| Values | Provider | What runs |
| --- | --- | --- |
| `values-local.yaml` | KWOK | Autoscaler and the KWOK controller; nodes are simulated, no containers run on them |
| `values-prod.yaml` | `externalgrpc` | Autoscaler and the Nebius adapter (`apps/nebius-autoscaler`), mutual TLS between them |
| none (`ci`, `local-lite`) | | No Deployment |

In local the autoscaler is given to the chart as `simulated` plus `--cloud-provider=kwok`: with `cloudProvider: kwok` the upstream chart creates its own sample node templates.

## Order and timing

1. Temporary (preemptible) pools, named `<pool>-preemptible`, then regular pools: `priorities.yaml`. Do not set `expanderPriorities` as well, both create the same ConfigMap.
2. A group that gives no node in 5 minutes is backed off and the next one is tried.
3. An empty node is removed after 10 minutes.

Two settings are needed only for simulated nodes: `enable-csi-node-aware-scheduling=false` (no kubelet creates `CSINode`, and every loop aborts without it) and `max-node-startup-time=5m` (a registered node that never becomes ready is otherwise treated as upcoming for 15 minutes, which delays the fallback).

## Production

Argo CD application: `clusters/prod/apps/cluster-autoscaler.yaml`. The adapter runs as the Deployment and Service `nebius-autoscaler:8086`, pinned by digest. It may reach DNS, `compute.api.nebius.cloud` and `tokens.iam.api.nebius.cloud`; only the autoscaler may connect to it.

Create these objects in the namespace `cluster-autoscaler` outside Git. The adapter pod does not start without them.

| Object | Keys | Content |
| --- | --- | --- |
| ConfigMap `nebius-autoscaler-pools` | `config.yaml` | Pool configuration, format in [apps/nebius-autoscaler](../../../apps/nebius-autoscaler/README.md) |
| Secret `nebius-autoscaler-machine-configs` | `<pool>.yaml` | Node configuration from `talos/prod/generate.sh`; holds cluster keys |
| Secret `nebius-autoscaler-credentials` | `credentials.json` | Key of the Nebius service account `autoscaler` |

The pool configuration must set:

- `provisionTimeout: 5m`. The adapter's value overrides `--max-node-provision-time`, and its default is 15 minutes.
- `machineConfigFile: /etc/machine-configs/<pool>.yaml` for every pool.
- `gpuLabel: ai-platform/gpu-type`.
- For temporary servers, a second pool `<pool>-preemptible` with `preemptible: true`, the same `machineConfigFile` and the same `template.labels` as the regular pool. Both then join with the same node labels.

The adapter reads the pool configuration at start, so restart it after a change.

Certificates come from cert-manager (`platform/network/ingress`). The autoscaler reads its client certificate at start, so it needs a restart before the certificate expires (90 days, renewed 30 days early).

## Depends on

- cert-manager (prod), the Kubernetes API server and cluster DNS.
- The Nebius API and the objects above (prod).

## Verification

- `make test-scaling-network`: allowed and forbidden directions in the policy files; `AIP_STANDINS=1 tests/network/scaling_test.sh` enforces them on a throwaway cluster.
- `make test-priorities`: matching order, without a cluster.
- `make test-nodes`: chart render, image digests and policy, without a cluster.
- `AIP_LIVE=1 make test-nodes` on a cluster with the chart installed: scale-up, fallback to a regular server, removal. Takes about 25 minutes. Install:

```sh
helm dependency build platform/gpu/cluster-autoscaler
helm upgrade --install cluster-autoscaler platform/gpu/cluster-autoscaler -n cluster-autoscaler --create-namespace \
  -f platform/gpu/cluster-autoscaler/values-local.yaml
```
