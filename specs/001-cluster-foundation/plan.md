# Implementation Plan: Кластер, інфраструктура як код і власні образи

**Branch**: `001-cluster-foundation` | **Date**: 2026-12-27 | **Spec**: [spec.md](./spec.md)

## Summary

Локальний кластер Talos у Docker із Cilium, модулі OpenTofu для Nebius із тестами на імітації провайдера, адаптер Cluster Autoscaler на Go і пайплайн, який публікує підписані образи в GHCR.

## Technical Context

**Language/Version**: Go для адаптера, HCL для OpenTofu, Bash для скриптів

**Primary Dependencies**: Talos Linux, Cilium, OpenTofu, Cluster Autoscaler, Cosign, Trivy

**Storage**: S3 для стану OpenTofu, спільна файлова система для ваг

**Testing**: go test, tofu test, перевірки Bash

**Target Platform**: Kubernetes на Talos Linux, профілі `local`, `ci`, `stage`, `prod`

**Project Type**: infrastructure

**Performance Goals**: Перший запуск до 30 хвилин

**Constraints**: Без хмари, GPU і ручних кроків у local

**Scale/Scope**: 3 локальні вузли; у prod 3 системні, VPN і 4 пули GPU

Версії компонентів закріплюються під час реалізації у `mise.toml` і файлах чартів. Оновлення пропонує Renovate.

## Constitution Check

- I. Git: сервери, мережа й кластер описані в репозиторії; вручну створюються лише кореневі ключі.
- II. Local: кластер запускається без хмари, адаптер перевіряється на імітації API.
- V. Тести: перевірка кластера й контракт адаптера пишуться до реалізації.
- VII. Власний код: адаптер потрібен, бо готового провайдера для Nebius у Cluster Autoscaler немає.

Порушень немає.

## Project Structure

### Documentation (this feature)

```text
specs/001-cluster-foundation/
spec.md
plan.md
research.md
quickstart.md
tasks.md
contracts/autoscaler.md
```

### Source Code (repository root)

```text
├── .github/
│   └── workflows/
│       ├── checks.yml
│       ├── image.yml
│       ├── images-changed.yml
│       ├── infra.yml
│       └── nightly.yml
├── apps/
│   └── nebius-autoscaler/
│       ├── cmd/
│       │   └── main.go
│       ├── internal/
│       │   └── provider/
│       │       ├── provider_test.go
│       │       └── template.go
│       └── Dockerfile
├── clusters/
│   └── README.md
├── docs/
│   ├── runbooks/
│   │   ├── local.md
│   │   └── packages.md
│   ├── verification/
│   │   ├── deepseek.md
│   │   ├── nebius-autoscaler.md
│   │   └── nebius-csi.md
│   ├── conventions.md
│   ├── local-resources.md
│   └── structure.md
├── images/
│   ├── demo-data/
│   │   └── Dockerfile
│   └── local-model/
│       └── Dockerfile
├── infra/
│   ├── envs/
│   │   ├── prod/
│   │   └── README.md
│   └── modules/
│       ├── */
│       │   └── tests/
│       │       └── *.tftest.hcl
│       ├── dns/
│       ├── iam/
│       ├── network/
│       ├── nodes/
│       └── storage/
├── platform/
│   ├── data/
│   │   └── storage/
│   │       ├── local/
│   │       └── prod/
│   └── network/
│       └── cilium/
├── scripts/
│   ├── checks/
│   │   └── structure.py
│   └── local/
│       ├── doctor.sh
│       ├── down.sh
│       ├── purge.sh
│       └── up.sh
├── talos/
│   ├── ci/
│   │   └── cluster.yaml
│   ├── local/
│   │   ├── cluster.yaml
│   │   └── registry-mirrors.yaml
│   └── prod/
│       └── gpu-schematic.yaml
├── tests/
│   ├── cluster/
│   │   └── local_test.sh
│   └── images/
│       └── verify_test.sh
├── .pre-commit-config.yaml
├── Makefile
├── README.md
└── mise.toml
```

## Verification

| Рівень | Що перевіряється | Де записано результат |
| --- | --- | --- |
| local | Сценарії зі spec.md командами з [quickstart.md](./quickstart.md) | Звіт CI |
| Код prod | План, схеми, політики й тести без хмари | Звіт CI |
| Nebius | Окрема фаза в [tasks.md](./tasks.md) | `docs/verification/` |
