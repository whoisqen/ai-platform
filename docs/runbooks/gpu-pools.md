# Turning a GPU pool on by hand

Use this when a pool is needed outside its hours in [schedule.yaml](../../serving/schedule.yaml) (shared, closed, code, deepseek) and the change cannot wait for a pull request.

## Not built yet

No model is running in any pool yet: the prod Applications for `qwen-shared`, `qwen-closed` and `deepseek` are not deployed, and there is none for `qwen-code`. The KEDA schedule exists in `serving/chart` and [schedule.yaml](../../serving/schedule.yaml), but no prod Application passes it to the chart or enables autoscaling, so in prod nothing turns a pool on or off by time. Argo Workflows is not installed. The commands below have not been run against real models.

## First choice: the form

Submit "Night shift" in Argo Workflows as a member of `gpu-operators`: pick the pools, an end time and a reason. See [night-shift](../../platform/automation/night-shift/README.md). It turns itself off, the manual way below does not.

## By hand

Needs cluster administrator rights (`platform-admins`). `KUBECONFIG` must point to the cluster with the models. Deployment names are assumed to equal model names: `qwen-shared`, `qwen-closed`, `qwen-code`, `deepseek`.

1. Check the current state:

   ```bash
   NAME=<model>
   mise exec -- kubectl -n models get deployment/"$NAME" scaledobject/"$NAME"
   ```

2. Keep one replica. With a `ScaledObject`, a plain `kubectl scale` is undone by KEDA, so pause it at one replica. The pause overrides the schedule and load triggers, so if the model already runs more replicas, put that number instead of 1:

   ```bash
   mise exec -- kubectl -n models annotate scaledobject/"$NAME" autoscaling.keda.sh/paused-replicas=1 --overwrite
   ```

   Without a `ScaledObject` (Argo CD may undo this within minutes):

   ```bash
   mise exec -- kubectl -n models scale deployment/"$NAME" --replicas=1
   ```

3. Wait for the node and the model. A DeepSeek server takes its weights for up to 20 minutes:

   ```bash
   mise exec -- kubectl -n models get pods -l app.kubernetes.io/instance="$NAME" -o wide -w
   ```

   A pod in `Pending` waits for a node, see [cluster-autoscaler](../../platform/gpu/cluster-autoscaler/README.md) and the events of the pod.

## Turning it off again

Do this as soon as the work ends: a DeepSeek server costs 8 cards per hour, see [prices.yaml](../../serving/prices.yaml).

```bash
mise exec -- kubectl -n models annotate scaledobject/"$NAME" autoscaling.keda.sh/paused-replicas-
```

The empty node is removed 10 minutes later.

## Ending a night shift early

Delete the marker Jobs of the pool; KEDA then follows the other triggers again:

```bash
mise exec -- kubectl -n models delete jobs -l ai-platform/night-shift-pool=<pool>
```

Record in the pull request or the incident who turned the pool on, why and for how long.
