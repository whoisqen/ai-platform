# Implementation Plan: GitOps, CI/CD і перевірка образів

**Branch**: `002-gitops-delivery` | **Date**: 2026-12-27 | **Spec**: [spec.md](./spec.md)

## Summary

Argo CD з окремим набором застосунків для кожного профілю, перевірки на запускачах GitHub, тимчасовий кластер `ci` і політики Kyverno для образів.

## Technical Context

**Language/Version**: YAML, Bash, Python для метрик

**Primary Dependencies**: Argo CD, Helm, Kyverno, Cosign, Renovate, GitHub Actions

**Storage**: Git

**Testing**: kyverno test, перевірка схем, тимчасовий кластер

**Target Platform**: Kubernetes на Talos Linux, профілі `local`, `ci`, `stage`, `prod`

**Project Type**: infrastructure

**Performance Goals**: Перевірка pull request до 20 хвилин

**Constraints**: 4 ядра, 16 ГБ пам'яті, 14 ГБ диска в запускачі

**Scale/Scope**: Близько 25 застосунків

Версії компонентів закріплюються під час реалізації у `mise.toml` і файлах чартів. Оновлення пропонує Renovate.

## Constitution Check

- I. Git: ручні зміни повертаються, відкат є комітом.
- III. Безпека: чужий pull request не отримує секретів і не працює в кластері платформи.
- V. Тести: кожна політика має приклад дозволеного й забороненого ресурсу.

Порушень немає.

## Project Structure

### Documentation (this feature)

```text
specs/002-gitops-delivery/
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
│       ├── cluster-ci.yml
│       ├── infra-apply.yml
│       ├── infra-drift.yml
│       ├── manifests.yml
│       └── stage.yml
├── clusters/
│   ├── */
│   │   └── policies.yaml
│   ├── ci/
│   ├── local/
│   ├── local-lite/
│   ├── prod/
│   └── stage/
├── docs/
│   ├── runbooks/
│   │   ├── rollback.md
│   │   └── upgrade.md
│   ├── verification/
│   │   └── nebius-gitops.md
│   ├── conventions.md
│   └── delivery.md
├── infra/
│   └── modules/
│       └── github/
├── platform/
│   ├── delivery/
│   │   └── argocd/
│   │       └── waves.md
│   ├── network/
│   │   └── ingress/
│   └── security/
│       └── kyverno/
├── policies/
│   └── images/
│       ├── tests/
│       ├── own-images.yaml
│       └── public-images.yaml
├── scripts/
│   ├── ci/
│   │   ├── deploy.sh
│   │   └── image.sh
│   ├── local/
│   │   ├── dev.sh
│   │   ├── git.sh
│   │   └── registry.sh
│   └── reports/
│       └── dora.py
├── tests/
│   ├── ci/
│   │   └── infra_apply_test.sh
│   └── gitops/
│       ├── drift_test.sh
│       └── rollback_test.sh
├── .yamllint.yaml
└── renovate.json
```

## Verification

| Рівень | Що перевіряється | Де записано результат |
| --- | --- | --- |
| local | Сценарії зі spec.md командами з [quickstart.md](./quickstart.md) | Звіт CI |
| Код prod | План, схеми, політики й тести без хмари | Звіт CI |
| Nebius | Окрема фаза в [tasks.md](./tasks.md) | `docs/verification/` |
