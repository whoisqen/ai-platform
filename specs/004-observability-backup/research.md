# Research: Моніторинг, алерти й резервні копії

## Prometheus разом із Datadog

**Decision**: Prometheus зберігає 24 години для KEDA, Datadog тримає історію.

**Rationale**: Збій Datadog не зупиняє масштабування.

**Alternatives considered**: Лише Datadog зробив би масштабування залежним від зовнішнього сервісу.

## Алерти лише в робочий час

**Decision**: Уночі надходить тільки алерт про GPU, що працює без потреби.

**Rationale**: Це внутрішня платформа, збій може почекати до ранку.

**Alternatives considered**: Цілодобове чергування виправдане для клієнтських сервісів.

## Копії засобами баз

**Decision**: PostgreSQL, MongoDB і OpenBao копіюються власними інструментами в S3.

**Rationale**: Решта кластера відтворюється з Git, тому копіювати її не потрібно.

**Alternatives considered**: Velero копіює ресурси й диски, але додає ще один сервіс.

## Строк зберігання

**Decision**: 6 годин: 3 дні; щоденні: 14 днів; щотижневі: 8 тижнів.

**Rationale**: Покриває помилку, помічену наступного дня або через місяць, і не накопичує старі дані.

**Alternatives considered**: Зберігання на рік збільшує обсяг і довше тримає видалені чати.

## Перевірка копій у тимчасовому кластері

**Decision**: Кластер створюється, перевіряє дані й видаляється.

**Rationale**: Реальні дані не потрапляють у середовище, відкрите людям і агентам.

**Alternatives considered**: Відновлення поруч із prod відкрило б ці дані агентам.

## Логічні копії PostgreSQL

**Decision**: `pg_dump` кожні 6 годин.

**Rationale**: Кожна копія відновлюється сама, тому різні строки зберігання не ламають її.

**Alternatives considered**: Фізичні копії з архівом журналів дають меншу втрату, але потрібні всі журнали за час копії. Допустима втрата 24 години цього не вимагає.

## Неперевірене

- Чи дозволяє S3 Nebius окремо заборонити видалення; запасний варіант: версії об'єктів.
- Чи дозволяє SeaweedFS окремо заборонити видалення.

## Amendment 2026-12-30: model gateway usage

### Metric source

**Decision**: Agent Router metrics, scraped by Prometheus.

**Rationale**: The gateway sees every request, so no own exporter is needed.

**Checked in sources (v1.3.0)**: `gen_ai.client.token.usage`, `gen_ai.server.request.duration`, `gen_ai.server.time_to_first_token`; the example dashboard queries `gen_ai_client_token_usage_sum` by `gen_ai_token_type`.

**Not verified**: A live `/metrics` response, the error label, the department attribute from a request header.

### Cost

**Decision** (owner): Cost by department is shown and labelled as an estimate.

**Open**: The allocation method. Proposed: pool GPU-hour cost apportioned by token share. Idle capacity is then spread over the departments that used the pool; input and output tokens have equal weight unless decided otherwise.
