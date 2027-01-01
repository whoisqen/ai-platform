# Datadog monitors

The same alerts as in [observability/alerts](../../../observability/alerts/), for prod (004 T015). `tofu test` compares names, thresholds, durations and runbook links with the rule files.

The module is not yet wired into `infra/envs/` and has not been applied. A live Datadog has not seen any of these queries. The provider takes the Datadog keys and site (EU) from the environment.

Metric monitors only: the module does not read or send logs, traces or request texts. 004 T008 defines what exactly the agent collects.

## Mapping

| Alert | Monitors | Datadog metric |
| --- | --- | --- |
| `service.up` | three, tagged `signal:deployment`, `statefulset`, `database-primary` | `kubernetes_state.deployment.replicas_available` and `replicas_desired`, `statefulset.replicas_ready` and `replicas_desired`, `pdb.pods_healthy` |
| `backup.job_last_success` | one | `kubernetes_state.cronjob.duration_since_last_successful` |
| `gpu.idle_at_night` | one, plus a daily downtime 07:00–19:30 on working days | `dcgm.gpu_utilization` |
| `scale.model_not_ready` | one monitor and three downtimes outside 07:50-19:00 on working days | `kubernetes_state.deployment.replicas_ready` |
| `model.waiting` | one | `vllm.num_requests.waiting` |
| `model.cache_hit_ratio` | two, tagged `signal:agent` and `signal:chat` | `vllm.prefix_cache.hits` and `vllm.prefix_cache.queries` |
| `index.lag`, `index.mismatch` | one each | `indexer.lag_seconds`, `indexer.reconcile_mismatch_ratio` |
| `scale.second_replica_not_ready` | one monitor and three downtimes outside 10:00-17:00 on working days | `kubernetes_state.deployment.replicas_ready` |
| `cost.budget_50`, `cost.budget_80`, `cost.budget_100` | one each | `pool_cost.month_usd` |
| `cost.forecast` | one | `pool_cost.month_forecast_usd` |
| `cost.deepseek_day` | one | `pool_cost.deepseek_day_usd` |
| `cost.pool_off_schedule` | one monitor and a downtime 07:00-19:30 on working days | `kubernetes_state.deployment.replicas_desired` |

## What is only partly reproduced

`service.up`:

- there is no `up == 0` branch: target health checks depend on the agent configuration (T008);
- there is no CNPG pod readiness branch by `owner_kind="Cluster"`: Kubernetes State Metrics Core does not provide such a tag. A database is visible only through the PDB of the primary instance;
- for a StatefulSet, ready replicas are counted, not available ones;
- one failure can raise several alerts, because the signals are not combined;
- a stopped service (`desired = 0`) should give no data after division by zero. Not verified.

`backup.job_last_success`:

- a CronJob without a single success is not visible if others report: the agent does not collect `kube_cronjob_created`;
- a no-data notification stands in place of `absent()`. It works per group: a deleted or renamed CronJob raises a notification even when others report. Whether it fires if there has never been any data is not verified.

`gpu.idle_at_night`:

- the DCGM integration knows only `DCGM_FI_DEV_GPU_UTIL`. The agent will not collect the new name `DCGM_FI_DEV_GPU_UTIL_RATIO` (dcgm-exporter 4.10.0) without extra configuration (T008), and the monitor will be blind;
- the `pool` tag is not confirmed; `host` is used here instead of `instance`;
- like the Prometheus rule, the monitor knows no holidays.

`scale.model_not_ready`:

- the monitor knows no holidays and will notify on a holiday;
- a missing Deployment is not seen, unlike in the Prometheus rule;
- whether Datadog accepts the `IN` filter and notifies after a downtime is not verified.

`model.waiting`:

- the window is 1 minute instead of 30 seconds, and `keep_firing_for` is not reproduced;
- the agent does not scrape vLLM yet, so the metric and the `model_name` tag are unverified.

`model.cache_hit_ratio`:

- the floor of 100 prompt tokens per second is not reproduced, so low traffic can raise a notification;
- the agent does not scrape vLLM yet, so the metric names and the `model_name` tag are unverified.

`scale.second_replica_not_ready`:

- the monitor knows no holidays, and a missing Deployment is not seen.

Cost alerts:

- the `cost.budget_*`, `cost.forecast` and `cost.deepseek_day` monitors are blind: `pool_cost.*` are Prometheus recording rules that the agent does not collect, and missing data does not notify;
- `cost.deepseek_day` does not exclude canary days.

`cost.pool_off_schedule`:

- the night-shift KEDA exception is missing, so a night shift notifies;
- it alerts per Deployment, not per model; wildcards in the `IN` filter are not verified;
- the downtime hides `qwen-closed` and `qwen-code` running 07:00-07:30, and any pool running in working hours on a holiday.

`index.lag`, `index.mismatch`:

- the indexer has no chart and nothing scrapes it yet, so the monitors are blind and the metric names are unverified; missing data does not notify.

In general:

- there is no `keep_firing_for: 5m`: an alert closes at the first healthy point (US2.3).

## Day and night (US2.2)

The split follows [platform/monitoring/alertmanager](../../../platform/monitoring/alertmanager/):

| Monitors | Recipient | Muted |
| --- | --- | --- |
| `gpu.idle_at_night`, `cost.pool_off_schedule` (`night_page:true`) | `notification_targets` | only by their own working-hours downtimes |
| `scale.model_not_ready`, `scale.second_replica_not_ready` (`route:on-call`) | `notification_targets` | outside their windows and outside 07:00-19:00 |
| all others, on-call copy (`route:on-call`) | `notification_targets` | outside 07:00-19:00 on working days, weekends, holidays of 2027 |
| all others, Jira copy (`route:jira`, key `<signal>_ticket`) | `jira_targets` | 07:00-19:00 Monday to Friday |

Unlike Alertmanager:

- on a weekday holiday the Jira copy is muted until 19:00, and a failure that ends earlier leaves no ticket;
- a recovery during a mute is not sent, so a ticket opened at night is not closed by the module;
- holidays after 2027 are added by hand, together with Alertmanager.

Not verified on a live Datadog: the downtimes by monitor tags, their notification when they end, holiday dates already past at apply time, and the `@jira-...` handle, which needs the Jira integration set up in Datadog first.

## Name sources

- [Kubernetes State Metrics Core metrics, datadog-agent 7.87.0](https://github.com/DataDog/datadog-agent/blob/7.87.0/pkg/collector/corechecks/cluster/ksm/kubernetes_state_defaults.go) and [transformations](https://github.com/DataDog/datadog-agent/blob/7.87.0/pkg/collector/corechecks/cluster/ksm/kubernetes_state_transformers.go)
- [Metric tags, integrations-core dcgm-6.0.1](https://github.com/DataDog/integrations-core/blob/dcgm-6.0.1/kubernetes_state_core/metadata.csv)
- [DCGM metrics, integrations-core dcgm-6.0.1](https://github.com/DataDog/integrations-core/blob/dcgm-6.0.1/dcgm/datadog_checks/dcgm/metrics.py)

## Check

The module needs `notification_targets` and `jira_targets`.

```bash
make test-infra
```
