# Cluster Autoscaler

Adds a GPU node for a pending model replica and removes empty nodes (006 US3). Wrapper of the `cluster-autoscaler` chart 9.61.0 (autoscaler v1.37.0). Namespace: `cluster-autoscaler`.

## Profiles

| Values | Provider | What runs |
| --- | --- | --- |
| `values-local.yaml` | KWOK | Autoscaler and the KWOK controller; nodes are simulated, no containers run on them |
| `values-prod.yaml` | `externalgrpc` | Autoscaler talking to the Nebius adapter over mutual TLS |
| none (`ci`, `local-lite`) | | No Deployment |

In local the autoscaler is given to the chart as `simulated` plus `--cloud-provider=kwok`: with `cloudProvider: kwok` the upstream chart creates its own sample node templates.

## Order and timing

1. Temporary (preemptible) pools, named `<pool>-preemptible`, then regular pools: `priorities.yaml`. Do not set `expanderPriorities` as well, both create the same ConfigMap.
2. A group that gives no node in 5 minutes is backed off and the next one is tried.
3. An empty node is removed after 10 minutes.

Two settings are needed only for simulated nodes: `enable-csi-node-aware-scheduling=false` (no kubelet creates `CSINode`, and every loop aborts without it) and `max-node-startup-time=5m` (a registered node that never becomes ready is otherwise treated as upcoming for 15 minutes, which delays the fallback).

## Production: not ready

- The adapter is not deployed: `apps/nebius-autoscaler` has no chart and no published image digest. It must run in this namespace as the Service `nebius-autoscaler:8086` with the Secret `nebius-autoscaler-server-tls`, the flags `--tls-cert`, `--tls-key`, `--tls-client-ca=ca.crt`, and the label `app.kubernetes.io/name: nebius-autoscaler`. The chart renders its ingress policy (only the autoscaler, TCP 8086); its egress to the Nebius API is not opened.
- Certificates need cert-manager (`platform/network/ingress`). The autoscaler reads its client certificate at start, so it needs a restart before the certificate expires (90 days, renewed 30 days early).
- The adapter's `provisionTimeout` defaults to 15 minutes and overrides `max-node-provision-time`; its pool configuration must set 5 minutes.
- The adapter cannot order preemptible servers: `PoolConfig` has no such field, so a `-preemptible` pool would get regular servers.
- A temporary pool and its regular pool need the same `ai-platform/pool` node label, while `talos/prod/generate.sh` derives the label from the pool name.

## Depends on

- cert-manager (prod), the Kubernetes API server and cluster DNS.
- There is no Argo CD application for this chart yet.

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
