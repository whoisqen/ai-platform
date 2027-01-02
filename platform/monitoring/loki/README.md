# Loki

Зберігає журнали профілю `local` замість Datadog (004, T006). Простір імен: `monitoring`.

Чарт `grafana-community/loki` 22.8.1, Loki 3.7.11 за digest. Чарт `grafana/loki` 7.x описує себе як чарт Grafana Enterprise Logs, тому не взятий. Один процес (`Monolithic`), файлове сховище на PVC 5 ГіБ, схема `tsdb` v13, строк зберігання 72 години (припущення). Журнал доступу на 12 місяців (FR-011) тут не зберігається.

`values-prod.yaml` sets a 20 GiB volume and higher requests and limits (assumptions); the retention period is the same.

## Залежить від

- StorageClass за замовчуванням (`local-path` у `local`) і DNS кластера.
- Prometheus collects Loki metrics (job `loki`, egress to port 3100). Not verified on a cluster.
- Grafana has **no** Loki data source. [CVE-2026-111019](https://grafana.com/security/security-advisories/cve-2026-111019/) lets a Viewer make the data source call paths outside the Loki API, and every Grafana user here is a Viewer. Checked 2026-12-31 by web search only (grafana.com is not reachable from the session): no fixed version found. Connect it only after the advisory names a fixed version that this chart ships; `make test-loki-scrape` fails until then if it is added.
- Log collector: [../access-log](../access-log/README.md) (Vector) sends an allow-list of pod logs.
- Argo CD: `clusters/*/apps/loki.yaml`.

## Тексти запитів і відповідей

Забезпечено тут:

- власний журнал Loki на рівні `warn`: на рівні `info` тексти запитів LogQL, зокрема шукану фразу, записано в журнал Loki (перевірено на контейнері образу);
- `analytics.reporting_enabled: false`, без зовнішнього сховища й сповіщень; політика не дозволяє виходу за межі кластера, крім DNS;
- вхід лише від Grafana і Prometheus, строк зберігання 72 години.

Не забезпечено:

- Loki does not filter content: it keeps whatever is sent to it;
- services must not log texts; the collector reads only an allow-list and rebuilds access log records;
- перевірка контрольної фрази в живому кластері належить T004 (`tests/observability/no_prompts_test.py`);
- повідомлення рівнів `warn` і `error` можуть містити фрагменти запиту або рядка; перевірено лише один хибний запит.

## Права

Обліковий запис без ролей, токен API не монтується. Автентифікації немає (`auth_enabled: false`): хто досяг порту 3100, той може читати, писати й видаляти. Політика L4 не відрізняє читання від запису, тому Grafana теж може писати.

## Відкриті вразливості

Опублікованих advisory Loki, що зачіпають 3.7.11, не знайдено (GHSA-497x-rrr9-68jp виправлено у 3.6.4, GHSA-grj5-8x6q-hc9q у 2.3.0). `trivy image` 0.77.0 (2026-12-28, HIGH і CRITICAL) знаходить у бінарному файлі 4 CVE рівня HIGH без CRITICAL: CVE-2026-97044 (Go `stdlib` 1.26.10 і `golang.org/x/net` 0.62.0), CVE-2026-97048, CVE-2026-97049, CVE-2026-97053 (`stdlib`). Бібліотеки виправлено, але Loki 3.7.11 зібрано зі старими: потрібна нова версія образу.

## Мережа

Only the directions in `network-policy.yaml` are allowed, including the log collector. Grafana and Prometheus can technically write, because reading and writing share one port.

## Перевірка

Без кластера (потрібен доступ до репозиторію чарта): `mise exec -- tests/gitops/loki_test.sh`. The Prometheus wiring without helm: `make test-loki-scrape`.

Маніфести проходять перевірку схем Kubernetes 1.37.1; чарт заявляє лише `>=1.25`. Встановлення, PVC, видалення старих журналів, мережеві напрямки й межі ресурсів на живому кластері не перевірено.
