# Монітори Datadog

Ті самі алерти, що в [observability/alerts](../../../observability/alerts/), для prod (004 T015). Назви, пороги, тривалість і посилання на інструкції звіряє `tofu test` з файлами правил.

Модуль ще не підключений до `infra/envs/` і не застосовувався. Живий Datadog не бачив жодного з цих запитів. Ключі й сайт Datadog (ЄС) задає провайдер у середовищі.

Лише монітори метрик: журнали, трейси й тексти запитів модуль не читає та не надсилає. Що саме збирає агент, визначає 004 T008.

## Відповідність

| Алерт | Монітори | Метрика Datadog |
| --- | --- | --- |
| `service.up` | три, з мітками `signal:deployment`, `statefulset`, `database-primary` | `kubernetes_state.deployment.replicas_available` і `replicas_desired`, `statefulset.replicas_ready` і `replicas_desired`, `pdb.pods_healthy` |
| `backup.job_last_success` | один | `kubernetes_state.cronjob.duration_since_last_successful` |
| `gpu.idle_at_night` | один і щоденний простій 07:00–19:30 у робочі дні | `dcgm.gpu_utilization` |
| `scale.model_not_ready` | one monitor and three downtimes outside 07:50-19:00 on working days | `kubernetes_state.deployment.replicas_ready` |
| `model.waiting` | one | `vllm.num_requests.waiting` |
| `model.cache_hit_ratio` | two, tagged `signal:agent` and `signal:chat` | `vllm.prefix_cache.hits` and `vllm.prefix_cache.queries` |
| `index.lag`, `index.mismatch` | one each | `indexer.lag_seconds`, `indexer.reconcile_mismatch_ratio` |
| `scale.second_replica_not_ready` | one monitor and three downtimes outside 10:00-17:00 on working days | `kubernetes_state.deployment.replicas_ready` |
| `cost.budget_50`, `cost.budget_80`, `cost.budget_100` | one each | `pool_cost.month_usd` |
| `cost.forecast` | one | `pool_cost.month_forecast_usd` |
| `cost.deepseek_day` | one | `pool_cost.deepseek_day_usd` |
| `cost.pool_off_schedule` | one monitor and a downtime 07:00-19:30 on working days | `kubernetes_state.deployment.replicas_desired` |

## Що відтворено не повністю

`service.up`:

- гілки `up == 0` немає: перевірки стану цілей залежать від налаштування агента (T008);
- гілки готовності подів CNPG за `owner_kind="Cluster"` немає: Kubernetes State Metrics Core не дає такої мітки. Базу видно лише за PDB первинного екземпляра;
- для StatefulSet рахуються ready репліки, а не available;
- один збій може дати кілька алертів, бо сигнали не обʼєднуються;
- зупинений сервіс (`desired = 0`) має не давати даних після ділення на нуль. Не перевірено.

`backup.job_last_success`:

- CronJob без жодного успіху не видно, якщо інші звітують: `kube_cronjob_created` агент не збирає;
- замість `absent()` стоїть сповіщення про відсутність даних. Воно працює по групах: видалений чи перейменований CronJob дасть сповіщення, навіть коли інші звітують. Чи спрацює воно, якщо даних не було жодного разу, не перевірено.

`gpu.idle_at_night`:

- інтеграція DCGM знає лише `DCGM_FI_DEV_GPU_UTIL`. Нову назву `DCGM_FI_DEV_GPU_UTIL_RATIO` (dcgm-exporter 4.10.0) агент не збере без додаткового налаштування (T008), і монітор буде сліпим;
- мітку `pool` не підтверджено; замість `instance` тут `host`;
- свят, як і правило Prometheus, монітор не знає.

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

Загалом:

- `keep_firing_for: 5m` немає: алерт закривається з першою справною точкою (US2.3).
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

## Джерела назв

- [Метрики Kubernetes State Metrics Core, datadog-agent 7.87.0](https://github.com/DataDog/datadog-agent/blob/7.87.0/pkg/collector/corechecks/cluster/ksm/kubernetes_state_defaults.go) і [перетворення](https://github.com/DataDog/datadog-agent/blob/7.87.0/pkg/collector/corechecks/cluster/ksm/kubernetes_state_transformers.go)
- [Мітки метрик, integrations-core dcgm-6.0.1](https://github.com/DataDog/integrations-core/blob/dcgm-6.0.1/kubernetes_state_core/metadata.csv)
- [Метрики DCGM, integrations-core dcgm-6.0.1](https://github.com/DataDog/integrations-core/blob/dcgm-6.0.1/dcgm/datadog_checks/dcgm/metrics.py)

## Перевірка

The module needs `notification_targets` and `jira_targets`.

```bash
make test-infra
```
