# Cluster Autoscaler

So far only the order of node groups exists (006 T019): `priorities.yaml`, the ConfigMap `cluster-autoscaler-priority-expander` that Cluster Autoscaler reads with `--expander=priority` from its own namespace.

## Order

1. Temporary (preemptible) pools, named `<pool>-preemptible`.
2. Regular pools.

The file does not set the 5 minute switch to a regular server (US3.3). That needs autoscaler and adapter provisioning timeouts: a temporary group that fails to provide a node is backed off and the next priority is tried.

## Not built yet

- The chart, its values and the network policy (006 T017, T018). If the chart is used, do not set `expanderPriorities` as well: both create the same ConfigMap.
- The Nebius adapter cannot order preemptible servers: `PoolConfig` in `apps/nebius-autoscaler` has no such field, so a `-preemptible` pool would currently get regular servers.
- A temporary pool and its regular pool need the same `ai-platform/pool` node label, while `talos/prod/generate.sh` derives the label from the pool name.
- The default provisioning timeout of the adapter is 15 minutes, not 5.

## Verification

`make test-priorities` checks the matching order without a cluster. The autoscaler itself has not read this file.
