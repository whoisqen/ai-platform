# Service unavailable

The `service.up` alert: for more than 10 minutes the service from the `service` label has had no available replicas, no primary database instance, or not a single live metrics scrape target. Rule: [platform.yaml](../../observability/alerts/platform.yaml).

## What is still missing

`make local` installs only Cilium and local-path. Prometheus, kube-state-metrics and Alertmanager are not deployed, so the alert does not reach anyone yet. Argo CD, KEDA and the PostgreSQL operator are described by charts but are not installed. The commands below have not been verified on a cluster with these services.

## When to respond

Immediately during working hours; at night an outage waits until morning. The routes are described in [Alertmanager](../../platform/monitoring/alertmanager/README.md), but it is not yet deployed.

## Access in local

From the repository root. Take the `NS` and `SERVICE` values from the alert labels `namespace` and `service`.

```bash
export KUBECONFIG="$PWD/.local/ai-platform-local/kubeconfig"
NS=<namespace>
SERVICE=<service>
mise exec -- kubectl get nodes
mise exec -- kubectl -n "$NS" get deployments,statefulsets,poddisruptionbudgets,pods -o wide
mise exec -- kubectl -n "$NS" get events --sort-by=.lastTimestamp
```

The `service` label is the name of a Deployment, a StatefulSet, a database (CloudNativePG `Cluster`) or a metrics scrape job (`job`). Use the list to determine which it is.

## Deployment or StatefulSet

For a StatefulSet, write `statefulset/` instead of `deployment/`.

```bash
mise exec -- kubectl -n "$NS" describe deployment/"$SERVICE"
mise exec -- kubectl -n "$NS" logs deployment/"$SERVICE" --tail=100
```

- `Pending`: a node, resources or a volume are missing.
- `ImagePullBackOff`: the image does not exist or the package is private ([packages.md](packages.md)).
- `CrashLoopBackOff`: look at the log of the previous run.
- No pods at all: the namespace or ReplicaSet events contain `FailedCreate`, or Argo CD is not syncing the release. One possible reason is the [image policy](../../policies/images/) (`Deny`). Kyverno is not yet in `platform/`.

Take the pod name from the list above:

```bash
POD=<pod>
mise exec -- kubectl -n "$NS" describe pod/"$POD"
mise exec -- kubectl -n "$NS" logs pod/"$POD" --previous --tail=100
mise exec -- kubectl -n "$NS" describe replicasets
```

If the model server does not start because of the weights:

```bash
mise exec -- kubectl -n "$NS" logs deployment/"$SERVICE" -c check-weights
```

If the cause is temporary, restart:

```bash
mise exec -- kubectl -n "$NS" rollout restart deployment/"$SERVICE"
mise exec -- kubectl -n "$NS" rollout status deployment/"$SERVICE" --timeout=10m
```

## PostgreSQL database

Only when the operator is installed. The databases are in the `postgres` namespace.

```bash
mise exec -- kubectl -n postgres get clusters.postgresql.cnpg.io
mise exec -- kubectl -n postgres describe clusters.postgresql.cnpg.io/"$SERVICE"
mise exec -- kubectl -n postgres get pods,persistentvolumeclaims -l cnpg.io/cluster="$SERVICE"
mise exec -- kubectl -n postgres logs -l app.kubernetes.io/name=cloudnative-pg --tail=100
```

Do not delete the `Cluster` or the PVC: the data disappears with them.

## Pods are ready but the alert remains

Then the metrics scrape target is not responding (`up == 0`). Check the metrics port and the network rules of the service: `mise exec -- kubectl -n "$NS" get networkpolicies`.

## After a release change

If the failure started after a change in Git, revert it with a `git revert` commit through a pull request. When Argo CD is installed, the sync status is shown by: `mise exec -- kubectl -n argocd get applications`.

A manual change in the cluster is allowed only during an incident and is moved to Git within a day. Argo CD with `selfHeal` may undo it.

## OpenBao

OpenBao is not yet deployed. Restoring from a backup requires the unseal key: where it is kept in prod is described in row R6 of [secrets.md](../secrets.md). Without the key the backup is useless.

## Closing

The alert closes 5 minutes after recovery. Check that the replicas are ready and record the cause in the ticket. Do not copy logs containing request or document texts into it.
