# Implementation Plan: Сервінг моделей, каталог і шлюз

**Branch**: `005-model-serving` | **Date**: 2026-12-27 | **Spec**: [spec.md](./spec.md)

## Summary

Agent Router як єдина точка входу, каталог моделей у Git, спільний чарт для vLLM, llama.cpp і симулятора, time-slicing для загального пулу.

## Technical Context

**Language/Version**: YAML, Python для перевірок

**Primary Dependencies**: vLLM, llm-d-inference-sim, llama.cpp, Agent Router, NVIDIA GPU Operator, fake-gpu-operator

**Storage**: Спільна файлова система для ваг

**Testing**: pytest, тести схем, навантаження симулятора

**Target Platform**: Kubernetes на Talos Linux, профілі `local`, `ci`, `prod`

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

## Amendment 2026-12-30: model routes, reasoning mode and semantic cache

### Approach

- Routes `code` and `reasoning` point to one DeepSeek V4.1 Flash deployment; `general` points to Qwen4-35B-A3B. Department pools stay as they are; in addition, DeepSeek is open only to `developers`.
- All DeepSeek replicas are identical. The gateway sets `chat_template_kwargs` per request: `thinking: true` on both routes, with `reasoning_effort` `max` on `reasoning`. On `code` the effort follows the kind of work: `low` for agent service steps (history compaction, session titles, commit messages), `high` by default, `xhigh` when the agent asks for it on hard tasks. `code` never accepts `max` or thinking off. The levels are confirmed by the code quality measurement before release. The limits on reasoning requests apply to the `reasoning` route only.
- One DeepSeek replica is a whole 8 x H200 server; any replica serves either mode, so no capacity is reserved per mode.
- One Deployment named `deepseek` remains, so existing alerts, the schedule and the Datadog monitor stay valid.
- Conversation affinity (T022) applies unchanged. `code` priority is added on top of fair queuing between departments (T021).
- Fallback is one-way, DeepSeek to Qwen. The catalog contract allows mutual fallback; that does not apply to this pair.
- Reasoning limits are gateway limits on load, not per-employee quotas (FR-007): requests over the concurrency limit wait.
- The semantic cache is a separate, optional step in front of `general`. It is disabled by default and fails closed.

### Additional paths

```text
apps/gateway/semantic-cache.yaml      # to be added to docs/structure.md with T047
docs/verification/semantic-cache.md
tests/gateway/reasoning_mode_test.py
tests/gateway/semantic_cache_test.py
tests/quality/sets/semantic-cache.jsonl
```

### Constitution Check

- III. Denied by default: the semantic cache is off until measured, and unknown eligibility bypasses it.
- IV. Data: entries are separated by department, stay inside the cluster and are not written to logs or metrics.
- VII. Own code: a ready component is preferred; vLLM Semantic Router is evaluated first (T044).
