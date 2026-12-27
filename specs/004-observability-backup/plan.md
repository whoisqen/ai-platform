# Implementation Plan: Моніторинг, алерти й резервні копії

**Branch**: `004-observability-backup` | **Date**: 2026-12-27 | **Spec**: [spec.md](./spec.md)

## Summary

Prometheus у кожному профілі, Datadog у prod, алерти в робочий час, копії кожні 6 годин зі строком зберігання й автоматична щотижнева перевірка.

## Technical Context

**Language/Version**: YAML, HCL, Python

**Primary Dependencies**: Prometheus, Grafana, Loki, Datadog, Langfuse, SeaweedFS

**Storage**: S3 для копій, ClickHouse для Langfuse

**Testing**: promtool, pytest, тест відновлення

**Target Platform**: Kubernetes на Talos Linux, профілі `local`, `ci`, `stage`, `prod`

**Project Type**: infrastructure

**Performance Goals**: Алерт до 12 хвилин від початку збою

**Constraints**: Без текстів запитів поза кластером

**Scale/Scope**: Prometheus зберігає 24 години

Версії компонентів закріплюються під час реалізації у `mise.toml` і файлах чартів. Оновлення пропонує Renovate.

## Constitution Check

- IV. Дані: тексти запитів не залишають кластер, це перевіряє автотест.
- VI. Відновлення: копії перевіряються щотижня, кожен алерт має інструкцію.

Порушень немає.

## Project Structure

### Documentation (this feature)

```text
specs/004-observability-backup/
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
│       └── restore-check.yml
├── docs/
│   ├── runbooks/
│   ├── verification/
│   │   ├── nebius-alerts.md
│   │   └── nebius-backup.md
│   ├── local-resources.md
│   └── postmortem-template.md
├── infra/
│   └── modules/
│       ├── datadog/
│       └── storage/
│           └── retention.tf
├── observability/
│   ├── alerts/
│   │   ├── tests/
│   │   ├── backup.yaml
│   │   └── platform.yaml
│   ├── dashboards/
│   ├── slo/
│   └── README.md
├── platform/
│   ├── data/
│   │   ├── backup/
│   │   └── postgres/
│   │       └── backup.yaml
│   └── monitoring/
│       ├── access-log/
│       ├── alertmanager/
│       ├── datadog/
│       ├── grafana/
│       ├── langfuse/
│       ├── loki/
│       └── prometheus/
├── scripts/
│   ├── backup/
│   │   └── restore-check.sh
│   ├── checks/
│   │   └── runbooks.py
│   └── local/
│       └── s3.sh
└── tests/
    ├── backup/
    │   ├── restore_test.sh
    │   └── retention_test.sh
    ├── network/
    │   └── monitoring_test.sh
    └── observability/
        └── no_prompts_test.py
```

## Verification

| Рівень | Що перевіряється | Де записано результат |
| --- | --- | --- |
| local | Сценарії зі spec.md командами з [quickstart.md](./quickstart.md) | Звіт CI |
| Код prod | План, схеми, політики й тести без хмари | Звіт CI |
| Nebius | Окрема фаза в [tasks.md](./tasks.md) | `docs/verification/` |
