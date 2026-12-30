# GPU cost alerts

Alerts `cost.*` from [cost.yaml](../../observability/alerts/cost.yaml); the dashboard is "GPU cost". No cost alert blocks anyone: chat keeps working over the budget, and a person decides what to stop.

Spend is the desired replicas of the model Deployments multiplied by the server price from [prices.yaml](../../serving/prices.yaml). Disks, CPU nodes, network, storage, drain and empty-node delay are not included, so the provider invoice is higher. Nothing here has been run on a cluster with GPU.

For the hours and cost by pool of the last 24 hours, with Prometheus reachable at `localhost:9090`:

```bash
python3 scripts/reports/cost.py --prometheus http://localhost:9090
```

The script needs PyYAML. Compare `covered_hours` with 24: hours without samples are unknown, not free.

## Monthly budget

`cost.budget_50`, `cost.budget_80` and `cost.budget_100`: the month total (Europe/Kyiv) reached $10,000, $16,000 or $20,000.

1. Find the pool that spent the most on the dashboard.
2. Check [schedule.yaml](../../serving/schedule.yaml) and running night shifts or canary releases.
3. Tell the budget owner. Change the schedule or the replica limits only through a pull request.

Any gap in Prometheus or kube-state-metrics data is spend that is not counted. The total restarts from zero if Prometheus has no data for more than 23 hours or loses its volume. Compare with the provider invoice.

## Forecast

`cost.forecast`: the month total plus the schedule for the rest of the month is over $20,000. A month with 22 workdays is over the budget on the schedule alone. Load, night shifts and canary releases are not predicted. Act as for the monthly budget, while there is still time to change the schedule.

## DeepSeek daily cost

`cost.deepseek_day`: DeepSeek cost over $900 since midnight (Europe/Kyiv); a scheduled workday costs about $842.

Check the number of replicas and why it grew: load, a manual start or a night shift. A day with a canary release is excluded only if the new release is a Deployment named `deepseek-<suffix>` (unverified, 008 T011).

## Pool running outside the schedule

`cost.pool_off_schedule` wakes the on-call person: `deepseek`, `qwen-closed` or `qwen-code` (the `service` label) has had replicas for 30 minutes outside the hours of [schedule.yaml](../../serving/schedule.yaml), and no night shift keeps it. A DeepSeek server costs $43.20 an hour.

1. Check whether someone started the model on request or for a night shift and still needs it. The night-shift exclusion relies on a KEDA trigger that does not exist yet (006 T023, unverified).
2. `KUBECONFIG` must point to the cluster with the models; take `NS` from the `namespace` label:

```bash
NS=<namespace>
mise exec -- kubectl -n "$NS" get deployments -l app.kubernetes.io/name=model-server
mise exec -- kubectl -n "$NS" get horizontalpodautoscalers
```

3. If nobody needs it, fix the schedule or the scaling rule through a pull request. Scaling by hand is allowed only during an incident: `mise exec -- kubectl -n "$NS" scale deployment/<name> --replicas=0`.
4. Check that the node was removed: a stopped replica alone does not stop the payment.

A replica that `canaryHold` keeps at night also fires this alert, because no metric shows the hold yet: silence it in Alertmanager for the canary period.
