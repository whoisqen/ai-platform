# Implementation Plan: Випуск моделей: тести, canary і відкат

**Branch**: `008-model-release` | **Date**: 2026-12-27 | **Spec**: [spec.md](./spec.md)

## Summary

Тести якості й швидкості в Argo Workflows, ваги canary в маршрутах шлюзу, автоматичний відкат за метриками Prometheus.

## Technical Context

**Language/Version**: Python, YAML

**Primary Dependencies**: Argo Workflows, Agent Router, Prometheus, Langfuse

**Storage**: Результати тестів у S3

**Testing**: pytest із двома симуляторами

**Target Platform**: Kubernetes на Talos Linux, профілі `local`, `ci`, `stage`, `prod`

**Project Type**: infrastructure

**Performance Goals**: Відкат до 2 хвилин

**Constraints**: Один випуск одночасно

**Scale/Scope**: 100 задач коду, 150 питань, по 20 задач на відділ

Версії компонентів закріплюються під час реалізації у `mise.toml` і файлах чартів. Оновлення пропонує Renovate.

## Constitution Check

- I. Git: збільшення частки canary йде через pull request, відкат фіксується в Git після виконання.
- V. Тести: пороги перевіряються на навмисно погіршеній версії.
- VI. Відновлення: попередня версія готова до кінця canary.

Є одне відхилення, його описано в Complexity Tracking.

## Project Structure

### Documentation (this feature)

```text
specs/008-model-release/
spec.md
plan.md
research.md
quickstart.md
tasks.md
```

### Source Code (repository root)

```text
├── .github/
│   └── workflows/
│       └── models.yml
├── apps/
│   ├── gateway/
│   │   ├── canary.yaml
│   │   └── tracing.yaml
│   ├── librechat/
│   │   └── feedback/
│   └── mcp-servers/
│       └── internal/
│           └── release/
├── docs/
│   ├── runbooks/
│   │   ├── model-rollback.md
│   │   └── quality-feedback.md
│   ├── verification/
│   │   └── model-release.md
│   └── model-release.md
├── platform/
│   └── automation/
│       ├── model-release/
│       │   ├── rollback.yaml
│       │   └── workflow.yaml
│       └── model-tests/
│           └── workflow.yaml
├── scripts/
│   └── models/
│       ├── compare.py
│       └── promote.sh
├── serving/
│   ├── catalog/
│   │   └── local/
│   └── chart/
└── tests/
    ├── network/
    │   └── release_test.sh
    ├── quality/
    │   └── result.schema.json
    └── release/
        ├── fixtures/
        ├── canary_test.py
        ├── rollback_test.py
        └── trace_test.py
```

## Verification

| Рівень | Що перевіряється | Де записано результат |
| --- | --- | --- |
| local | Сценарії зі spec.md командами з [quickstart.md](./quickstart.md) | Звіт CI |
| Код prod | План, схеми, політики й тести без хмари | Звіт CI |
| Nebius | Окрема фаза в [tasks.md](./tasks.md) | `docs/verification/` |

## Complexity Tracking

| Violation | Why Needed | Simpler Alternative Rejected Because |
| --- | --- | --- |
| Частка canary тимчасово відрізняється від Git | Відкат має тривати до 2 хвилин | Pull request із перевірками триває до 20 хвилин |
