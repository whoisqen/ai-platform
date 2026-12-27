# Implementation Plan: Сервінг моделей, каталог і шлюз

**Branch**: `005-model-serving` | **Date**: 2026-12-27 | **Spec**: [spec.md](./spec.md)

## Summary

Agent Router як єдина точка входу, каталог моделей у Git, спільний чарт для vLLM, llama.cpp і симулятора, time-slicing для загального пулу.

## Technical Context

**Language/Version**: YAML, Python для перевірок

**Primary Dependencies**: vLLM, llm-d-inference-sim, llama.cpp, Agent Router, NVIDIA GPU Operator, fake-gpu-operator

**Storage**: Спільна файлова система для ваг

**Testing**: pytest, тести схем, навантаження симулятора

**Target Platform**: Kubernetes на Talos Linux, профілі `local`, `ci`, `stage`, `prod`

**Project Type**: infrastructure

**Performance Goals**: Перший токен до 1,5 с у prod

**Constraints**: 96 ГБ пам'яті на картку

**Scale/Scope**: 115 одночасних генерацій

Версії компонентів закріплюються під час реалізації у `mise.toml` і файлах чартів. Оновлення пропонує Renovate.

## Constitution Check

- II. Local: симулятор віддає ті самі метрики, що vLLM.
- IV. Дані: кеш відділів розділений.
- VII. Власний код: лише чарт і перевірки, шлюз і сервер моделей готові.

Порушень немає.

## Project Structure

### Documentation (this feature)

```text
specs/005-model-serving/
spec.md
plan.md
research.md
quickstart.md
tasks.md
contracts/model-catalog.md
```

### Source Code (repository root)

```text
├── .github/
│   └── workflows/
│       └── models.yml
├── apps/
│   └── gateway/
│       ├── affinity.yaml
│       ├── auth.yaml
│       ├── cache-salt.yaml
│       ├── fallback.yaml
│       ├── limits.yaml
│       ├── queue.yaml
│       └── routes.yaml
├── clusters/
│   ├── ci/
│   ├── local/
│   └── local-lite/
├── docs/
│   ├── runbooks/
│   │   └── add-model.md
│   ├── verification/
│   │   ├── gpu-sharing.md
│   │   ├── model-performance.md
│   │   └── model-quality.md
│   └── local-resources.md
├── observability/
│   └── alerts/
│       └── cache.yaml
├── platform/
│   └── gpu/
│       ├── fake-gpu/
│       └── gpu-operator/
├── scripts/
│   └── checks/
│       └── gpu-budget.py
├── serving/
│   ├── catalog/
│   │   ├── local/
│   │   ├── prod/
│   │   ├── tests/
│   │   └── schema.json
│   ├── chart/
│   │   └── templates/
│   │       └── deployment.yaml
│   ├── weights/
│   ├── README.md
│   └── prompt-order.md
└── tests/
    ├── gateway/
    │   ├── fallback_test.py
    │   └── routing_test.py
    ├── network/
    │   └── serving_test.sh
    └── serving/
        └── gpu_sharing_test.sh
```

## Verification

| Рівень | Що перевіряється | Де записано результат |
| --- | --- | --- |
| local | Сценарії зі spec.md командами з [quickstart.md](./quickstart.md) | Звіт CI |
| Код prod | План, схеми, політики й тести без хмари | Звіт CI |
| Nebius | Окрема фаза в [tasks.md](./tasks.md) | `docs/verification/` |
