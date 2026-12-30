# Тести навантаження

Сценарій робочого дня етапу [009](../../specs/009-load-recovery/spec.md): чат, агент, пошук і файли разом. Модель потоків і профіль прогону описані в [model.md](model.md).

Жодне число нижче не виміряне: це вимоги з репозиторію або припущення.

## Вимоги з репозиторію

| ID | Показник | Значення | Джерело |
| --- | --- | --- | --- |
| F1 | Працівників | 230 | [README.md](../../README.md) |
| F2 | З них розробників | 130 | [README.md](../../README.md) |
| F3 | Одночасних генерацій | 115 | [009, US1](../../specs/009-load-recovery/spec.md) |
| F4 | Частка помилок | менше 1% | [009, SC-001](../../specs/009-load-recovery/spec.md) |
| F5 | Зростання затримки чату, коли агенти займають свій пул | не більше 10% | [009, US1](../../specs/009-load-recovery/spec.md) |
| F6 | Перший токен у чаті для 95% запитів, prod | до 1,5 с | [005, SC-010](../../specs/005-model-serving/spec.md) |
| F7 | Відповідь із бази знань для 95% запитів, prod | до 10 с | [007, SC-009](../../specs/007-assistants-knowledge/spec.md) |
| F8 | Нова репліка додається, коли зайнята частка місць | 70% | [006, US2](../../specs/006-gpu-autoscaling/spec.md) |
| F9 | Максимум реплік Qwen на пул і DeepSeek | 4 і 4 | [006, plan](../../specs/006-gpu-autoscaling/plan.md) |
| F10 | Реплік шлюзу | 2 | [005, T011](../../specs/005-model-serving/tasks.md) |
| F11 | Квота запитів на працівника | немає | [005, FR-007](../../specs/005-model-serving/spec.md) |
| F12 | Ліміт тексту в чаті | 200 000 токенів | [007, T008](../../specs/007-assistants-knowledge/tasks.md) |
| F13 | Ліміти файлів | за таблицею | [007, file-limits](../../specs/007-assistants-knowledge/contracts/file-limits.md) |
| F14 | Вікно `qwen-shared` і `qwen-closed` | 256 000 токенів | [005, model-catalog](../../specs/005-model-serving/contracts/model-catalog.md) |
| F15 | Вікно `qwen-code` і `deepseek` | 512 000 токенів | [005, model-catalog](../../specs/005-model-serving/contracts/model-catalog.md) |
| F16 | Групи працівників | контракт груп | [003, groups](../../specs/003-identity-security/contracts/groups.md) |

Решта 100 працівників (F1 мінус F2) не розробники.

## Припущення

Значення припущень потрібні, щоб написати сценарій. Після вимірювань вони замінюються, а звіт у `docs/load-report.md` має називати значення, з якими виконано прогін.

| ID | Припущення | Значення | Чим замінити |
| --- | --- | --- | --- |
| A13 | Початок робочого дня. [006, US1](../../specs/006-gpu-autoscaling/spec.md) згадує 09:00 лише як час роботи другого сервера DeepSeek | 09:00 | Журнал шлюзу за тиждень пілоту |
| A1 | Кінець робочого дня | 18:00 | Журнал шлюзу за тиждень пілоту |
| A2 | Одночасні генерації агента з F3 | 70 | Метрики шлюзу за пулами |
| A3 | Одночасні генерації чату без пошуку й файлів | 30 | Метрики шлюзу за пулами |
| A4 | Одночасні генерації після пошуку в базі знань | 10 | Кількість викликів `search_docs` |
| A5 | Одночасні генерації з доданим файлом | 5 | Кількість завантажень у чаті |
| A6 | Час до першого токена в симуляторі | 1 с | Вимірювання vLLM на Nebius |
| A7 | Швидкість генерації в симуляторі | 50 токенів за секунду | Вимірювання vLLM на Nebius |
| A8 | Активні сесії агента в пік | 50 | Журнал агента |
| A9 | Генерацій агента на одну задачу | 10 | Журнал агента |
| A10 | Помилка | 5xx, 429, обірвана відповідь, інший неочікуваний 4xx або тайм-аут | Рішення власника платформи |
| A11 | Тайм-аут одного запиту разом із чергою | 120 с | Значення `apps/gateway/limits.yaml` |
| A12 | Поріг F4 діє також для кожного потоку окремо | менше 1% | Рішення власника платформи |

Розміри запитів і відповідей, розподіл людей за відділами й тривалості фаз теж є припущеннями; вони записані в [model.md](model.md).

## Межі локального прогону

- Симулятор замість моделі: перевіряється стійкість сервісів, а не швидкість і якість моделей ([009, Assumptions](../../specs/009-load-recovery/spec.md)).
- F6 і F7 є цілями Nebius. Локальна затримка залежить від A6 і A7, тому не є підтвердженням F6 чи F7.
- F5 локально порівнює два прогони між собою і показує вплив через спільні частини: шлюз, чергу, пошук. Вплив на спільні картки симулятор не відтворює.

## Running the workday load

`make test-load` runs [workday.js](workday.js) with k6 against a running platform and then [evaluate.py](evaluate.py), which compares chat latency of P3 and P2. `make test-load-script` checks the script itself against a local stub, without a platform.

```bash
BASE_URL=https://chat.localhost:8443/v1 SSL_CERT_FILE=$PWD/.local/local-ca.crt \
  MODEL_AGENT=local-simulator MODEL_CHAT=local-simulator INLINE_ONLY=1 PROMPT_SCALE=0.1 make test-load
```

| Variable | Default | Meaning |
| --- | --- | --- |
| `BASE_URL` | required | OpenAI-compatible address of the gateway, ending in `/v1` |
| `MODEL_AGENT` | required | model of the agent flow, the agent pool |
| `MODEL_CHAT` | required | model of chat, search and files, the chat pool |
| `SEARCH_URL`, `FILES_URL` | required without `INLINE_ONLY` | MCP endpoint with `search_docs`; upload endpoint that takes a multipart `file` |
| `INLINE_ONLY` | off | `1` runs generations only and reports FR-001 as not verified |
| `TOKEN` | none | bearer token sent with every request |
| `PHASES` | `P1,P2,P3,P4,P5` | phases to run, in this order |
| `TIME_SCALE` | `1` | factor for phase durations |
| `PROMPT_SCALE` | `1` | factor for input and answer sizes, for models with a small window |
| `SUMMARY` | `.local/load-summary.json` | k6 summary |

Simulator capacity per replica times replicas must give at least 100 slots in the agent pool and 65 in the chat pool (70% occupancy, F8). The script cannot set or read this: record the values in the report. With one model for both flows F5 is reported as not verified.

Limits of the script:

- Latency is the full answer time and the time to the first byte. The first byte equals the first token only if the server sends no headers before it.
- A search or files unit spends part of its time in the search call or upload, so concurrent generations are below 115 by that share.
- The search call and the upload have not run against real services: `search_docs` (007 T018) and the chat app do not exist yet.
