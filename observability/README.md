# observability

Вміст моніторингу: панелі, цілі та правила алертів.
Prometheus і Grafana встановлює `platform/monitoring/`.
Панель стану платформи: `dashboards/platform.json`; перевірка: `python3 -B observability/dashboards/dashboards_test.py`.
Алерти: `alerts/platform.yaml`, `alerts/backup.yaml`, `alerts/models.yaml`, `alerts/cache.yaml`, `alerts/cost.yaml` і `alerts/index.yaml`; перевірка: `python3 -B observability/alerts/tests/alerts_test.py` (потрібні promtool і PyYAML).
Availability and latency targets: `slo/`; check: `python3 -B observability/slo/slo_test.py` (part of `make test-alerts`). Nothing computes compliance over the window yet.
`gpu.idle_at_night` skips the shared pools: `gpu:utilization:ratio` drops series with `pool="shared"` and nodes whose `ai-platform/pool` label is `shared` or `shared-preemptible`.

Gateway usage and estimated cost: `dashboards/model-gateway.json`. CI (`make test-dashboards`) rejects a panel that queries a name missing from `dashboards/metric-names.txt` (`scripts/checks/dashboard_metrics.py`).
Recording rules of the estimate: `alerts/cost-estimate.yaml` (checked by `make test-alerts`) records `gateway:deployment_cost_dollars:hourly`, `gateway:department_tokens:rate1h` and `gateway:department_cost_dollars:hourly`. Each pool's cost is split by the token share of its departments over the last hour; unlabelled tokens stay in the share of the whole, and a pool without tokens is assigned to nobody.

## Як читати перелік

- **Показник** є стабільною назвою для панелей, цілей і алертів. Правила Prometheus і Datadog називаються за нею (004 SC-006). Назви метрик Datadog тут не задані.
- **Метрика** показує джерело даних, а не готовий запит. Правила й пороги описують 004 T007, T012 і T013.
- **Вимога** має вигляд `етап пункт`: `US1.2` означає сценарій 1, приклад 2.
- Статуси:
  - **підтв.**: назву знайдено в коді чи документації вказаної версії. Живу відповідь `/metrics` не перевіряли, кластера ще немає;
  - **не підтв.**: назву, мітку або поведінку в джерелі не підтверджено;
  - **власна**: метрики ще немає, її треба створити.

## Мітки

Gateway metrics: route is `gen_ai_backend` (`<namespace>/<AIServiceBackend>`, one backend per route today), model is `gen_ai_request_model`, department is `department` (the group of the verified token, `apps/gateway/metrics.yaml`; absent for a user with no department group and on retried requests). There is no separate route label.

У метриках і мітках немає текстів запитів, відповідей і документів, імен працівників та ідентифікаторів розмов (004 FR-002). Відділ позначається лише назвою групи.

## Сервіси та шлюз

Зупинений сервіс може не лишити ряду `up`: коли под зникає з виявлення цілей, ряд пропадає, а не стає 0. Тому відсутність ряду теж означає недоступність, і правило перевіряє ще й `service.available_replicas`, `service.statefulset_available` і стан баз. Бази CNPG не мають Deployment чи StatefulSet: зниклий под видно лише за PDB первинного екземпляра, тому `enablePDB` не можна вимикати.

| Показник | Метрика | Вимога | Джерело | Статус |
| --- | --- | --- | --- | --- |
| `service.up` | `up` | 004 US2.1, US2.3, SC-001, T012 (99%) | [prom] | підтв. |
| `service.available_replicas` | `kube_deployment_status_replicas_available` | 004 US2.1, SC-001, T012 | [ksm-deploy] | підтв. |
| `service.statefulset_available` | `kube_statefulset_status_replicas_available`, `kube_statefulset_replicas` | 004 US2.1, T013 | [ksm-sts] | підтв. |
| `service.database_pod_ready` | `kube_pod_status_ready{condition}`, `kube_pod_owner{owner_kind="Cluster"}` | 004 US2.1, T013 | [ksm-pod], [cnpg-pod] | підтв. |
| `service.database_primary_healthy` | `kube_poddisruptionbudget_status_current_healthy`, PDB `<база>-primary` | 004 US2.1, T013 | [ksm-pdb], [cnpg-pdb] | підтв. |
| `service.alert_state` | `ALERTS{alertname,alertstate}` | 004 US2.1, US2.3 | [prom-alerts] | підтв. |
| `service.restarts` | `kube_pod_container_status_restarts_total` | 004 US2.1 | [ksm-pod] | підтв. |
| `node.pool` | `kube_node_labels{label_ai_platform_pool}`, exposed by the kube-state-metrics label allowlist | 004 US2.2 | [ksm-node] | підтв. [ksm-node] |
| `gateway.requests` | `gen_ai_server_request_duration_seconds_count` | 004 US1.1, US4.1 | [ar-test], [ar-dash] | підтв. |
| `gateway.error_ratio` | той самий лічильник із міткою `error_type`, частка від усіх | 004 US1.1, US4.1, T012 | [ar-code] | не підтв.: `error_type="_OTHER"` is in the code, requests rejected before routing are not counted |
| `gateway.latency` | `gen_ai_server_request_duration_seconds_bucket` | 004 US1.1, US4.1, T012 | [ar-dash] | підтв. |
| `gateway.first_token` | `gen_ai_server_time_to_first_token_seconds_bucket`, p95 | 005 SC-010 (1,5 с), 004 US4.1 | [ar-dash] | підтв. |
| `gateway.tokens` | `gen_ai_client_token_usage_sum{gen_ai_token_type}`, only `input` and `output` | 004 US4.1 | [ar-code], [ar-test] | підтв. |
| `gateway.time_per_output_token` | `gen_ai_server_time_per_output_token_seconds_bucket`, streaming only | 004 US4.1 | [ar-code], [ar-dash] | підтв. |
| `gateway.department` | `gen_ai_client_token_usage_sum` and `gen_ai_server_request_duration_seconds_count` by label `department`, set through `controller.metricsRequestHeaderAttributes` from the verified token group (`apps/gateway/metrics.yaml`) | 004 US4.2, 005 US4.4 | [ar-doc], [ar-code] | не підтв.: rendered and tested without a cluster; the label was not observed live |
| `gateway.cost` | estimate: `kube_deployment_status_replicas_ready` in `models` per deployment times its price per replica: catalog gpu.count times the pool platform price in `serving/prices.yaml` | 004 US4.3 | [ksm-deploy] | підтв. |
| `gateway.cost_by_department` | estimate: recorded `gateway:department_cost_dollars:hourly`, pool cost by the token share of the department | 004 US4.2, US4.3 | [ksm-deploy], [ar-code] | не підтв.: needs label `department` on a live cluster |
| `gateway.denied` | відповіді 403 | 005 US2.2 | немає | не підтв.: чи рахує їх Agent Router або Envoy |
| `gateway.fallback` | запити, де відповіла не та модель: `gen_ai_original_model`, `gen_ai_response_model`, `gen_ai_backend` | 005 US4.1, FR-006 | [ar-doc] | не підтв.: мітки є, поведінку при переході не перевірено |
| `gateway.queue_by_department` | черга за відділом | 005 FR-009, US4.4 | немає | не підтв.: такої метрики не знайдено, чергу перевіряє 005 T011 |
| `gateway.requests_to_stopped_model` | запити до вимкненої моделі | 006 US2.2, T013 | немає | власна: `apps/gateway/metrics.yaml` |

## Моделі

vLLM: мітки `model_name` і `engine`. Лічильники в коді названі без `_total`, суфікс додає клієнтська бібліотека.

| Показник | Метрика vLLM 0.36.0 | Симулятор 1.1.0 | Вимога | Статус |
| --- | --- | --- | --- | --- |
| `model.running` | `vllm:num_requests_running` | так | 006 US2.1, US2.3 | підтв. [vllm], [sim] |
| `model.waiting` | `vllm:num_requests_waiting` | так | 004 US1.1, 006 US2 | підтв. [vllm], [sim] |
| `model.slot_usage` | `vllm:num_requests_running` / `max-num-seqs` із конфігурації | чисельник | 006 US2.1 (70%) | підтв. чисельник; метрики максимуму не знайдено |
| `model.kv_cache_usage` | `vllm:kv_cache_usage_perc`, від 0 до 1 | так | 006 T012 | підтв. [vllm], [sim] |
| `model.cache_hit_ratio` | `vllm:prefix_cache_hits_total` / `vllm:prefix_cache_queries_total`, у токенах | так, лише з `--enable-kvcache` | 005 T024 (агент 80%, чат 40%) | підтв. [vllm], [sim]; поділ агента й чату за `model_name` є припущенням |
| `model.first_token` | `vllm:time_to_first_token_seconds` | так | 005 SC-010 | підтв. [vllm], [sim] |
| `model.inter_token` | `vllm:inter_token_latency_seconds` | так | 004 US1.1 | підтв. [vllm], [sim] |
| `model.latency` | `vllm:e2e_request_latency_seconds` | так | 004 US1.1 | підтв. [vllm], [sim] |
| `model.finished` | `vllm:request_success_total{finished_reason}` | так | 004 US1.1 | підтв. [vllm], [sim] |
| `model.http_errors` | `http_requests_total{handler,method,status}`, `status="5xx"` | немає в переліку | 004 US1.1 | підтв. назву [vllm-http], [vllm-instr]; групування статусів узято з [pfi], версію бібліотеки в образі не перевірено |

Симулятор заявляє лише частину метрик vLLM ([sim-doc]) і в коді додає тільки мітку `model_name`, без `engine`. Запити не повинні залежати від `engine`. Метрики `vllm:prefix_cache_*` симулятор віддає лише з `--enable-kvcache` і `POD_IP`: чарт задає `POD_IP`, а прапорець вмикається через `extraArgs` у файлі значень чарта (`serving/README.md`). Збіг назв перевіряє 006 T004.

llama.cpp у `local` віддає `/metrics`: образ `local-model` вмикає його змінною `LLAMA_ARG_ENDPOINT_METRICS=1`.

| Показник | Метрика llama.cpp 1.2.0 | Статус |
| --- | --- | --- |
| `model.running` | `llamacpp:requests_processing` | підтв. [llama] |
| `model.waiting` | `llamacpp:requests_deferred` | підтв. [llama] |
| `model.slot_usage` | `llamacpp:requests_processing` / кількість слотів із конфігурації | підтв. чисельник [llama] |
| `model.cache_hit_ratio` | `llamacpp:prompt_tokens_cached_total` / (`llamacpp:prompt_tokens_cached_total` + `llamacpp:prompt_tokens_total`), бо другий лічильник не містить кешованих токенів | підтв. [llama] |
| `model.kv_cache_usage`, `model.first_token` | немає в переліку | не підтв. |

## GPU

Назви залежать від версії dcgm-exporter, а версію GPU Operator ще не закріплено.

| Показник | dcgm-exporter 4.10.0 | dcgm-exporter 4.8.4 і fake-gpu-operator 0.2.1 | Вимога | Статус |
| --- | --- | --- | --- | --- |
| `gpu.utilization` | `DCGM_FI_DEV_GPU_UTIL_RATIO` (частка) | `DCGM_FI_DEV_GPU_UTIL` (%) | 004 US1, US2.2 | підтв. [dcgm], [dcgm-old], [fake] |
| `gpu.memory_used` | `DCGM_FI_DEV_FB_USED_BYTES` (байти) | `DCGM_FI_DEV_FB_USED` (МіБ) | 004 US1, 005 SC-006 (90 ГіБ) | підтв. [dcgm], [dcgm-old], [fake] |
| `gpu.memory_free` | `DCGM_FI_DEV_FB_FREE_BYTES` | `DCGM_FI_DEV_FB_FREE` | 005 SC-006 | підтв. [dcgm], [dcgm-old], [fake] |
| `gpu.idle_at_night` | завантаження 0 поза розкладом | так само | 004 US2.2 | власна (правило); поріг і тривалість у spec не задані |

Імітація в `local` віддає старі назви, тому правила мають зводити обидва варіанти до назви показника. Пам'ять окремої моделі на спільній картці (time-slicing) з цих метрик не підтверджено. Межу на модель перевіряє `scripts/checks/gpu-budget.py` за каталогом.

## Масштабування та розклад

| Показник | Метрика | Вимога | Джерело | Статус |
| --- | --- | --- | --- | --- |
| `scale.replicas_desired` | `kube_deployment_spec_replicas` | 006 US2 | [ksm-deploy] | підтв. |
| `scale.replicas_ready` | `kube_deployment_status_replicas_ready` | 006 US2, US1.3 | [ksm-deploy] | підтв. |
| `scale.replicas_max` | `kube_horizontalpodautoscaler_spec_max_replicas` | 006 FR-005, US2.4 | [ksm-hpa] | підтв. |
| `scale.model_not_ready` | 0 готових реплік о 07:50 робочого дня в кожної моделі, яка за розкладом уже мала запуститися | 006 US1.3 | [ksm-deploy] | власна (правило у `alerts/models.yaml`); назви Deployment не підтв., прогрів (006 T009) ще не входить у готовність |
| `scale.second_replica_not_ready` | `kube_deployment_status_replicas_ready` | 006 US1, T028 | [ksm-deploy] | власна (rule in `alerts/models.yaml`); Deployment name unverified |
| `scale.schedule_active` | `keda_scaler_active{scaledObject,scaler}` | 006 US1.4 (свята) | [keda] | підтв. назву; придатність для календаря не перевірено |
| `scale.scaler_errors` | `keda_scaler_detail_errors_total`, `keda_scaled_object_errors_total` | 006 US2.5 і недоступний Prometheus | [keda] | підтв. |
| `scale.night_shift` | `keda_scaler_active` тригера нічної зміни | 006 US4.1 | [keda] | не підтв.: тригер ще не описаний (006 T023) |
| `nodes.count` | `cluster_autoscaler_nodes_count{state}` | 006 US3 | [ca] | підтв. |
| `nodes.unschedulable_pods` | `cluster_autoscaler_unschedulable_pods_count` | 006 US3.1 | [ca] | підтв. |
| `nodes.failed_scale_ups` | `cluster_autoscaler_failed_scale_ups_total{reason}` | 006 US3.3 | [ca] | підтв. |
| `nodes.errors` | `cluster_autoscaler_errors_total` | 006 US3 | [ca] | підтв. |

Назви Cluster Autoscaler звірено з документом пропозиції у тегу 1.37.0, не з кодом.

## Cost

Rules: `alerts/cost.yaml`; the dashboard is `dashboards/cost.json`. Spend is desired replicas multiplied by the server price of `serving/prices.yaml`; disks, CPU nodes, network, storage, drain and empty-node delay are not included.
Prometheus keeps 24 hours, so month and day totals are recording rules that add to their previous value: a gap longer than 23 hours or a lost Prometheus volume restarts them from zero.

| Показник | Метрика | Вимога | Джерело | Статус |
| --- | --- | --- | --- | --- |
| `cost.budget_50`, `cost.budget_80`, `cost.budget_100` | `pool_cost:month_usd` | 009 US3.1 | `alerts/cost.yaml` | підтв. |
| `cost.forecast` | `pool_cost:month_forecast_usd` | 009 T013, SC-008 | `alerts/cost.yaml` | підтв. |
| `cost.deepseek_day` | `pool_cost:deepseek_day_usd` | 009 T013 | `alerts/cost.yaml` | підтв. |
| `cost.pool_hourly` | `pool_cost:usd_per_hour` | 009 US3 | `alerts/cost.yaml` | підтв. |
| `cost.pool_off_schedule` | `kube_deployment_spec_replicas`, `keda_scaler_active` | 009 US3.2, T014 | [ksm-deploy], [keda] | не підтв.: night-shift trigger name (006 T023) and Deployment names |

## Копії

| Показник | Метрика | Вимога | Джерело | Статус |
| --- | --- | --- | --- | --- |
| `backup.job_last_success` | `kube_cronjob_status_last_successful_time` | 004 FR-004 | [ksm-cron] | підтв. |
| `backup.job_created` | `kube_cronjob_created` | 004 FR-004, US3.2 | [ksm-cron] | підтв. |
| `backup.job_failed` | `kube_job_status_failed` | 004 FR-004 | [ksm-job] | підтв. |
| `backup.last_object_age` | вік останньої копії в S3, окремо для кожної бази | 004 US3.2 (12 годин) | немає | власна: 004 T020, T021, T024 |
| `backup.restore_last_success` | час і результат щотижневого відновлення | 004 FR-009, US3 | немає | власна: 004 T023 |

Успішний CronJob не доводить, що копія є в сховищі. Відновлення йде в тимчасовому кластері, тому основний Prometheus отримує лише «успіх» або «помилка».

## Knowledge index

| Показник | Метрика | Вимога | Джерело | Статус |
| --- | --- | --- | --- | --- |
| `index.lag` | `indexer_lag_seconds` | 007 US3.1, T025 (15 minutes) | `apps/indexer` | не підтв.: in our code and unit tests, not scraped yet (the indexer has no chart) |
| `index.mismatch` | `indexer_reconcile_mismatch_ratio` | 007 T024, T025 (0.5%) | `apps/indexer` | не підтв.: in our code and unit tests, not scraped yet |

## Моніторинг і мережа

| Показник | Метрика | Вимога | Джерело | Статус |
| --- | --- | --- | --- | --- |
| `monitoring.storage_used` | `prometheus_tsdb_storage_blocks_bytes`, `prometheus_tsdb_retention_limit_bytes` | 004, заповнений диск Prometheus | [tsdb] | підтв. |
| `monitoring.volume_free` | `kubelet_volume_stats_available_bytes`, `kubelet_volume_stats_capacity_bytes` | 004, заповнений диск Prometheus | [kubelet] | підтв. |
| `network.dropped` | `cilium_drop_count_total{reason,direction}` | 004 T003 | [cilium] | підтв. |

## Що ще не покрито метриками

Контрольна фраза (004 SC-004), розділення кешу між відділами (005 FR-005) і завершення відповідей перед зупинкою репліки (006 FR-004) перевіряються тестами, а не метриками.

[prom]: https://github.com/prometheus/docs/blob/2397028e2a89442aa38efd02d61b3c7cdff32b96/docs/concepts/jobs_instances.md
[prom-alerts]: https://github.com/prometheus/prometheus/blob/v3.17.0/docs/configuration/alerting_rules.md
[tsdb]: https://github.com/prometheus/prometheus/blob/v3.17.0/tsdb/db.go
[kubelet]: https://github.com/kubernetes/kubernetes/blob/v1.37.4/pkg/kubelet/metrics/metrics.go
[ksm-pod]: https://github.com/kubernetes/kube-state-metrics/blob/v2.21.0/docs/metrics/workload/pod-metrics.md
[ksm-deploy]: https://github.com/kubernetes/kube-state-metrics/blob/v2.21.0/docs/metrics/workload/deployment-metrics.md
[ksm-node]: https://github.com/kubernetes/kube-state-metrics/blob/v2.21.0/docs/metrics/cluster/node-metrics.md
[ksm-sts]: https://github.com/kubernetes/kube-state-metrics/blob/v2.21.0/docs/metrics/workload/statefulset-metrics.md
[ksm-pdb]: https://github.com/kubernetes/kube-state-metrics/blob/v2.21.0/docs/metrics/policy/poddisruptionbudget-metrics.md
[cnpg-pod]: https://github.com/cloudnative-pg/cloudnative-pg/blob/v1.31.0/internal/controller/cluster_create.go
[cnpg-pdb]: https://github.com/cloudnative-pg/cloudnative-pg/blob/v1.31.0/pkg/specs/poddisruptionbudget.go
[ksm-hpa]: https://github.com/kubernetes/kube-state-metrics/blob/v2.21.0/docs/metrics/workload/horizontalpodautoscaler-metrics.md
[ksm-cron]: https://github.com/kubernetes/kube-state-metrics/blob/v2.21.0/docs/metrics/workload/cronjob-metrics.md
[ksm-job]: https://github.com/kubernetes/kube-state-metrics/blob/v2.21.0/docs/metrics/workload/job-metrics.md
[ar-code]: https://github.com/theagentrouter/agent-router/blob/v1.3.0/internal/metrics/genai.go
[ar-doc]: https://github.com/theagentrouter/agent-router/blob/v1.3.0/site/docs/capabilities/observability/metrics.md
[ar-test]: https://github.com/theagentrouter/agent-router/blob/v1.3.0/tests/data-plane/vcr/prometheus_metrics_test.go
[ar-dash]: https://github.com/theagentrouter/agent-router/blob/v1.3.0/examples/monitoring/grafana-dashboard.json
[vllm]: https://github.com/vllm-project/vllm/blob/v0.36.0/vllm/v1/metrics/loggers.py
[vllm-http]: https://github.com/vllm-project/vllm/blob/v0.36.0/rust/src/metrics/src/api_server.rs
[vllm-instr]: https://github.com/vllm-project/vllm/blob/v0.36.0/vllm/entrypoints/serve/instrumentator/metrics.py
[pfi]: https://github.com/trallnag/prometheus-fastapi-instrumentator/blob/v7.1.0/src/prometheus_fastapi_instrumentator/instrumentation.py
[sim]: https://github.com/llm-d/llm-d-inference-sim/blob/v1.1.0/pkg/engine/vllm/metrics.go
[sim-doc]: https://github.com/llm-d/llm-d-inference-sim/blob/v1.1.0/docs/metrics.md
[llama]: https://github.com/ggml-org/llama.cpp/blob/v1.2.0/tools/server/server-task.cpp
[dcgm]: https://github.com/NVIDIA/dcgm-exporter/blob/4.10.0/etc/default-counters.csv
[dcgm-old]: https://github.com/NVIDIA/dcgm-exporter/blob/4.8.4/etc/default-counters.csv
[fake]: https://github.com/run-ai/fake-gpu-operator/blob/v0.2.1/internal/status-exporter/export/metrics/metrics.go
[keda]: https://github.com/kedacore/keda/blob/v2.21.2/pkg/metricscollector/prommetrics.go
[ca]: https://github.com/kubernetes/autoscaler/blob/cluster-autoscaler-1.37.0/cluster-autoscaler/proposals/metrics.md
[cilium]: https://github.com/cilium/cilium/blob/v1.20.6/Documentation/observability/metrics.rst

Версії тут лише ті, за якими звірено назви. Закріплено вже llama.cpp 1.2.0; решту обирають задачі розгортання, після чого назви треба звірити повторно.
