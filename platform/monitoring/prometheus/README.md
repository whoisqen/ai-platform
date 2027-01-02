# Prometheus

Зберігає метрики 24 години для панелей, алертів і KEDA (004, T005; FR-001). Простір імен `monitoring`, реліз `prometheus`. Адреса: `http://prometheus.monitoring.svc:9090`.

Чарт `prometheus-community/prometheus` 31.3.4: Prometheus v3.17.0 і kube-state-metrics v2.21.0, образи за digest, по одній репліці. Pushgateway, node-exporter і config-reloader вимкнено.

## Залежить від

- API-сервера Kubernetes (лише kube-state-metrics), DNS кластера й диска 5 ГіБ.
- KEDA: ціль `keda-operator.keda.svc:8080`. Доки KEDA не встановлена, алерт `service.up` її бачить як недоступну.

## Цілі

Статичні: `prometheus`, `kube-state-metrics`, `loki`, `keda-operator`. Репліки `local-simulator` знаходяться за DNS headless Service (`dns_sd_configs`). The prod vLLM servers `deepseek`, `qwen-shared` and `qwen-closed` are scraped the same way through their own headless Service on port 8000; a model scaled to zero has no target. Port 8000 also serves inference, so the network policy lets Prometheus reach that too. Not verified on a GPU cluster. The same way the `model-gateway` job scrapes the Agent Router sidecar in the Envoy pods (port 1064, `platform/network/agent-router`). Its job name is not a Deployment name, because Envoy Gateway generates that one, so `service.up` can report a gateway outage under two service names. Інтервал збору й обчислення правил 30 с (група `gpu` в `observability/alerts` обчислюється раз на хвилину). Назва job має дорівнювати назві Deployment, кожна ціль має мітку `namespace`.

`dcgm-exporter` (headless Service of `platform/gpu/gpu-operator`) and `indexer` are found by DNS like the model servers; a name without DNS records gives no target. kube-state-metrics also lists nodes and exposes their `ai-platform/pool` label, which keeps the shared pools out of `gpu.idle_at_night`.

Новий сервіс додається трьома змінами: `scrape_configs` у `values.yaml`, egress у `network-policy.yaml` і дозвіл входу в політиці сервісу. Ще не збираються: Envoy's own metrics, Cluster Autoscaler, Cilium.

**Kubelet не збирається**, тому панель `monitoring.volume_free` порожня. Вузли Talos мають самопідписаний сертифікат kubelet, а збір без перевірки віддав би токен будь-кому, хто видає себе за вузол. Потрібні `rotate-server-certificates` і схвалення сертифікатів у `talos/`.

`values-prod.yaml` sets the prod sizing: a 20 GiB volume with `retentionSize` 16 GB and higher requests and limits (assumptions); the retention stays 24 hours.

## Правила

`files/rules/` містить посилання на `observability/alerts/`, вони потрапляють у ConfigMap `prometheus-rules`. Зміни підхоплює `--config.auto-reload`. Алерти отримує [Alertmanager](../alertmanager/README.md) (`alertmanager.monitoring.svc:9093`); маршрути й отримувачі описані там.

## Права

- Prometheus не має токена API і прав у кластері.
- kube-state-metrics має лише `list` і `watch` на `cronjobs`, `deployments`, `horizontalpodautoscalers`, `jobs`, `poddisruptionbudgets`, `pods`, `statefulsets`. Секретів не читає.

## Обмеження

- Чарт kube-state-metrics не дає задати `enableServiceLinks: false`.
- Порт 9090 не має автентифікації; доступ обмежує лише мережа (Grafana й оператор KEDA).
- Межі ресурсів і розмір диска не вимірювались.
- Вразливості (перевірено 2026-12-28, GitHub advisories репозиторіїв): усі опубліковані для Prometheus виправлені до 3.17.0; для kube-state-metrics записів немає.
- Kubernetes 1.37: kube-state-metrics 2.21 зібрано з client-go 1.37; чарт вимагає лише `>=1.19`. Маніфести перевірено за схемами 1.37.4, на кластері не запускали.

## Мережа

Дозволено лише напрямки з `network-policy.yaml`. Порт 6443 не обмежений за адресою.

## Перевірка

Без кластера (потрібні `helm`, `kubeconform`, `promtool`, `kyverno`, PyYAML і доступ до репозиторію чарта): `PATH="$(dirname "$(mise which helm)"):$PATH" tests/observability/prometheus_test.sh`. Так береться Helm 4.3.3 з `mise.toml`, а `python3` лишається з PyYAML.

Наживо в `local` перевірено запуск подів, збір метрик симулятора й алерт `model.waiting` (`make demo`). Перезавантаження правил і заборонні напрямки не перевірялись.
