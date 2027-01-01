# GPU running without load

The `gpu.idle_at_night` alert: the utilization of the card from the `gpu` and `instance` labels has been 0 for 30 minutes before 07:00, after 19:00 or on a day off (Europe/Kyiv). At night this alert and `cost.pool_off_schedule` ([cost.md](cost.md#pool-running-outside-the-schedule)) wake people up: the card costs money. Rule: [platform.yaml](../../observability/alerts/platform.yaml).

## What is still missing

The repository has no GPU nodes in local, no GPU metrics exporter, no KEDA in the cluster, no `ScaledObject` rules and no model catalog entries in the profiles. The Prometheus, Alertmanager and GPU Operator charts exist but are not deployed. So the alert does not reach anyone yet, and the commands below have not been verified on a cluster with a GPU.

## Whether the alert is real

- The `shared` pool always runs according to [schedule.yaml](../../serving/schedule.yaml). If the card is from it, the alert is false: the card lacks the `pool="shared"` label in the metrics (relabel, unconfirmed). Do not switch the model off; fix the metric collection.
- The rule knows no holidays, while `schedule.yaml` has a holiday calendar.
- `instance` is the address of the metrics source and may not match the node name (unconfirmed).

## Who is occupying the card

`KUBECONFIG` must point to a cluster with GPUs. There is no GPU in `local`.

```bash
mise exec -- kubectl get nodes
mise exec -- kubectl get pods -A -l app.kubernetes.io/name=model-server -L ai-platform/pool -o wide
mise exec -- kubectl get pods -A -o json | mise exec -- jq -r '.items[] | select(any(.spec.containers[]; .resources.limits["nvidia.com/gpu"])) | [.metadata.namespace, .metadata.name, .spec.nodeName] | @tsv'
mise exec -- kubectl get deployments -A -l app.kubernetes.io/name=model-server
```

## What runs on the node from the alert

The mapping of `instance` to a node is not confirmed. Drop the port and compare the address with node or pod addresses (this is how the exporter pod and its node are found):

```bash
ADDRESS=<address from instance without the port>
mise exec -- kubectl get nodes -o wide
mise exec -- kubectl get pods -A -o wide --field-selector status.podIP="$ADDRESS"
NODE=<node>
mise exec -- kubectl get pods -A -o wide --field-selector spec.nodeName="$NODE"
```

If the node has no pods with a GPU, the model is already stopped and the paid node remains: the problem is in scaling the pool down. The autoscaler is not yet deployed and there is no documented procedure for deleting a node by hand: pass it to the infrastructure owner.

## If there is a model on the node

Take `NS` and `NAME` from the output:

```bash
NS=<namespace>
NAME=<deployment>
mise exec -- kubectl -n "$NS" get deployment/"$NAME" -o wide
mise exec -- kubectl -n "$NS" get horizontalpodautoscalers
```

## Action

1. Make sure no night-time load is expected (for example, a batch job that has not started computing yet).
2. If the model should have stopped on schedule, fix the schedule or `replicas.min` in the catalog entry through a pull request. `make test-schedule` checks the schedule.
3. If a pod with a GPU does not belong to any model from Git, find out who created it before stopping anything.
4. Stopping a replica by hand is allowed only during an incident: `mise exec -- kubectl -n "$NS" scale deployment/"$NAME" --replicas=0`. This is a temporary measure that the autoscaler or Argo CD may undo; move the change to Git within a day. Stopping a replica does not by itself remove the paid node: check that the number of nodes has decreased.

## Closing

The alert closes when the card gets load, disappears from the metrics or working hours begin. Record the cause in the ticket.
