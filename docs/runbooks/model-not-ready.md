# Model not ready

Alert `scale.model_not_ready`: on a working day from 07:50 to 19:00 (Europe/Kyiv) the model `deepseek`, `qwen-shared`, `qwen-closed` or `qwen-code` has had no ready replica for more than 5 minutes, or has no Deployment while others of these models exist. Rule: [models.yaml](../../observability/alerts/models.yaml).

## Not built yet

The repository has no records of these models in the profiles, no KEDA schedule for the pools (006 T008), no warm-up (006 T009), no fallback routes on the gateway (005 T020, 006 T014) and no Alertmanager. So the alert reaches nobody yet, and the commands below have not been run on a cluster with these models.

## Is the alert real

- Holidays come from [schedule.yaml](../../serving/schedule.yaml); the list in the rule must be updated together with the calendar.
- Deployment names are assumed to equal model names.
- A ready pod only means `/health` answers: warm-up is not checked yet, so no alert does not prove the model is warm.
- If none of the four models exists in the cluster, the alert does not fire.

## Diagnosis

`KUBECONFIG` must point to the cluster with the models. Take `NS` and `NAME` from the `namespace` and `service` labels; if there is no `namespace` label, the Deployment is missing.

```bash
NS=<namespace>
NAME=<service>
mise exec -- kubectl -n "$NS" get deployment/"$NAME"
mise exec -- kubectl -n "$NS" get pods -l app.kubernetes.io/instance="$NAME" -o wide
mise exec -- kubectl -n "$NS" describe pods -l app.kubernetes.io/instance="$NAME"
mise exec -- kubectl -n "$NS" logs deployment/"$NAME" --all-containers --tail=100
mise exec -- kubectl -n "$NS" get events --sort-by=.lastTimestamp
```

## Action

| What you see | What to do |
| --- | --- |
| No Deployment | Check that the model record and the Argo CD application are in Git; restore from Git, do not create by hand |
| `0/0` replicas | The schedule did not start the model: check `replicas` in the catalog record and [schedule.yaml](../../serving/schedule.yaml) |
| Pod `Pending` | No GPU node: check the quota and node events, hand over to the infrastructure owner |
| `check-weights` does not finish | Weights are not downloaded: [serving/weights](../../serving/weights/README.md) |
| Pod restarts | Read the `server` container log; if the failure started after a change in Git, revert it with `git revert` |

Changing the replica count by hand is allowed only during an incident: `mise exec -- kubectl -n "$NS" scale deployment/"$NAME" --replicas=1`. Argo CD or KEDA may undo it; move the change to Git within a day.

## Closing

The alert closes when a ready replica appears or the working day ends. Record the cause and the time the model became ready.

## Second DeepSeek replica

Alert `scale.second_replica_not_ready`: on a working day from 10:00 to 17:00 (Europe/Kyiv) `deepseek` has had fewer than two ready replicas. The schedule starts the second one at 09:30. One replica still answers, so requests wait in the queue rather than fail.

Diagnose it as above with `NAME=deepseek`. A `Pending` pod usually means there is no second 8-GPU server: check the quota and node events and hand over to the infrastructure owner.
