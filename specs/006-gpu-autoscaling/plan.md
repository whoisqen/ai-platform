# Implementation Plan: Розклад і масштабування GPU

**Branch**: `006-gpu-autoscaling` | **Date**: 2026-12-27 | **Spec**: [spec.md](./spec.md)

## Summary

KEDA поєднує розклад, метрики моделей і под-мітку нічної зміни. Cluster Autoscaler додає сервери: KWOK у local, адаптер Nebius у prod.

## Technical Context

**Language/Version**: YAML, Python, JavaScript для k6

**Primary Dependencies**: KEDA, Cluster Autoscaler, KWOK, Argo Workflows, k6

**Storage**: Немає

**Testing**: k6, pytest, перевірка вузлів

**Target Platform**: Kubernetes на Talos Linux, профілі `local`, `ci`, `stage`, `prod`

**Project Type**: infrastructure

**Performance Goals**: Нова репліка симулятора до 30 секунд

**Constraints**: Часовий пояс Europe/Kyiv

**Scale/Scope**: До 4 реплік Qwen на пул і 4 DeepSeek

Версії компонентів закріплюються під час реалізації у `mise.toml` і файлах чартів. Оновлення пропонує Renovate.

## Constitution Check

- I. Git: розклад і межі лежать у репозиторії, форма змінює лише час роботи.
- II. Local: репліки перевіряє симулятор, вузли перевіряє KWOK.
- VII. Власний код: форму дає Argo Workflows.

Порушень немає.

## Project Structure

### Documentation (this feature)

```text
specs/006-gpu-autoscaling/
spec.md
plan.md
research.md
quickstart.md
tasks.md
```

### Source Code (repository root)

```text
├── apps/
│   └── gateway/
│       ├── metrics.yaml
│       └── night-routes.yaml
├── docs/
│   ├── runbooks/
│   │   └── gpu-pools.md
│   └── verification/
│       ├── nebius-autoscaler.md
│       └── warmup-log.md
├── observability/
│   └── alerts/
│       └── models.yaml
├── platform/
│   ├── automation/
│   │   ├── argo-workflows/
│   │   └── night-shift/
│   │       ├── audit.yaml
│   │       └── template.yaml
│   └── gpu/
│       ├── cluster-autoscaler/
│       │   ├── priorities.yaml
│       │   ├── values-local.yaml
│       │   └── values-prod.yaml
│       └── keda/
├── serving/
│   ├── catalog/
│   ├── chart/
│   │   └── templates/
│   │       └── scaledobject.yaml
│   ├── warmup/
│   ├── prices.yaml
│   └── schedule.yaml
└── tests/
    ├── network/
    │   └── scaling_test.sh
    └── scaling/
        ├── README.md
        ├── metrics_test.py
        ├── night_shift_test.py
        ├── nodes_test.sh
        ├── scale_test.js
        └── schedule_test.py
```

## Verification

| Рівень | Що перевіряється | Де записано результат |
| --- | --- | --- |
| local | Сценарії зі spec.md командами з [quickstart.md](./quickstart.md) | Звіт CI |
| Код prod | План, схеми, політики й тести без хмари | Звіт CI |
| Nebius | Окрема фаза в [tasks.md](./tasks.md) | `docs/verification/` |
