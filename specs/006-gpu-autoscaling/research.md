# Research: Розклад і масштабування GPU

## Масштабування реплік: KEDA

**Decision**: Розклад і метрики Prometheus в одному правилі, підтримка нуля.

**Rationale**: Стандартний HPA не вміє йти до нуля за розкладом.

**Alternatives considered**: Knative потребує власного мережевого шару.

## Форма: Argo Workflows

**Decision**: Готовий інтерфейс із параметрами й правами.

**Rationale**: Немає власного вебзастосунку.

**Alternatives considered**: Окремий портал довелося б підтримувати.

## Запуск DeepSeek о 07:00

**Decision**: Година запасу до 08:00.

**Rationale**: Створення сервера, завантаження до 20 хвилин і прогрів.

**Alternatives considered**: Запуск о 07:30 не лишав запасу на затримку сервера.

## DeepSeek replicas during the day

**Decision** (owner, 2026-12-30, budget $20,000 per month): on workdays the first replica starts at 07:00, the second at 09:30 so it is warmed up by 10:00; two run until 17:00, one from 17:00 to 19:00, zero at night and weekends (start on request). Scale-down waits for in-flight answers.

**Rationale**: Two replicas cover the peak hours; the monthly estimate is in [serving/README.md](../../serving/README.md).

**Alternatives considered**: A second replica from 08:00 until 19:00 costs about $3,200 more per month and exceeds the budget.

## Неперевірене

- Час створення сервера на 8 карток у Nebius.
