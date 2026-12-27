# Implementation Plan: Навантаження, відновлення й контроль витрат

**Branch**: `009-load-recovery` | **Date**: 2026-12-27 | **Spec**: [spec.md](./spec.md)

## Summary

Сценарій k6 для мішаного навантаження, повне відтворення кластера з Git і копії, контроль витрат за годинами роботи пулів.

## Technical Context

**Language/Version**: JavaScript для k6, Python, Bash, HCL

**Primary Dependencies**: k6, OpenTofu, Prometheus

**Storage**: S3 із копіями

**Testing**: k6, повне відновлення

**Target Platform**: Kubernetes на Talos Linux, профілі `local`, `ci`, `stage`, `prod`

**Project Type**: infrastructure

**Performance Goals**: 115 одночасних генерацій

**Constraints**: Без гарячого резерву

**Scale/Scope**: 230 користувачів

Версії компонентів закріплюються під час реалізації у `mise.toml` і файлах чартів. Оновлення пропонує Renovate.

## Constitution Check

- VI. Відновлення: кластер повністю видаляється й відтворюється.
- VIII. Вимірювання: опублікований показник має посилання на звіт.

Порушень немає.

## Project Structure

### Documentation (this feature)

```text
specs/009-load-recovery/
spec.md
plan.md
research.md
quickstart.md
tasks.md
```

### Source Code (repository root)

```text
├── docs/
│   ├── runbooks/
│   │   └── disaster-recovery.md
│   ├── verification/
│   │   ├── comparison.md
│   │   ├── disaster-recovery.md
│   │   ├── pilot.md
│   │   └── summary.md
│   ├── load-report.md
│   └── onboarding.md
├── infra/
│   └── envs/
│       └── prod/
│           └── tests/
│               └── relocation.tftest.hcl
├── observability/
│   └── alerts/
│       ├── tests/
│       │   └── cost_test.yaml
│       └── cost.yaml
├── scripts/
│   └── reports/
│       └── cost.py
├── serving/
│   ├── catalog/
│   │   └── gpu-types.yaml
│   └── prices.yaml
├── tests/
│   ├── chaos/
│   ├── cost/
│   │   └── no_block_test.py
│   ├── disaster/
│   │   └── full_test.sh
│   └── load/
│       ├── README.md
│       ├── model.md
│       └── workday.js
└── README.md
```

## Verification

| Рівень | Що перевіряється | Де записано результат |
| --- | --- | --- |
| local | Сценарії зі spec.md командами з [quickstart.md](./quickstart.md) | Звіт CI |
| Код prod | План, схеми, політики й тести без хмари | Звіт CI |
| Nebius | Окрема фаза в [tasks.md](./tasks.md) | `docs/verification/` |
