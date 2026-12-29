# Research: Сервінг моделей, каталог і шлюз

## Шлюз: Agent Router

**Decision**: Маршрути, запасні моделі, перевірка токена.

**Rationale**: Єдиний вхід доступний без платної редакції.

**Alternatives considered**: LiteLLM обмежує єдиний вхід у безкоштовній версії.

## Спільна картка: time-slicing

**Decision**: Чотири частки, явна межа пам'яті кожної моделі.

**Rationale**: RTX PRO 6000 обслуговує малі моделі разом із чатом.

**Alternatives considered**: Окремі картки коштували б близько $1 310 на місяць кожна.

## Симулятор для навантаження

**Decision**: llm-d-inference-sim замість моделі.

**Rationale**: Перевіряє масштабування й шлюз без GPU.

**Alternatives considered**: Мала модель на процесорі не витримує 115 одночасних запитів.

## Неперевірене

- Стабільність DeepSeek на RTX PRO 6000; запасний варіант: 8 × H200.
- Кількість токенів на сторінку скану, оцінка 2,5 тисячі.
- Чи підтримує Agent Router справедливу чергу за відділом; запасний варіант: окрема черга перед шлюзом.

## Перевірка каталогу: jsonschema і PyYAML

**Decision**: `jsonschema==4.26.0` і `pyyaml==6.0.3`, закріплені з хешами; правила між полями й записами перевіряє `catalog_test.py`.

**Rationale**: Стандартна бібліотека Python не має JSON Schema і YAML, а JSON Schema не порівнює поля між собою й не звіряє записи.

**Alternatives considered**: `check-jsonschema` і `values.schema.json` у Helm усе одно потребували б коду для правил між записами.

## Завантаження ваг: власний скрипт на образі curl

**Decision**: Job запускає `serving/weights/fetch.sh`.
**Rationale**: треба звірити список файлів із сумою з каталогу, докачати обірване й поставити позначку лише після перевірки всіх файлів; `curl` і `sha256sum` дають це без власного образу.
**Alternatives considered**: `initContainer` у кожному поді повторював би завантаження та хешування.
**Відкрито до T008**: у каталозі немає поля репозиторію джерела й місця для файлів `SHA256SUMS`; том `model-weights` поки ніхто не створює.

## Заміри продуктивності

**Decision**: `vllm bench serve` у ноутбуці Colab на T4; власний код лише для матриці та звіту.

**Rationale**: Безкоштовно дає справжній GPU. Ціна токена рахується з виміряної швидкості й заданої ціни години картки.

**Обмеження**: Числа з T4 показують напрямок впливу параметрів, а не швидкість RTX PRO 6000. Доступність T4 у Colab не гарантована.

**Alternatives considered**: Пробні кредити Google Cloud не дають GPU без платного акаунта; оренда Nebius потребує бюджету.

## Встановлення шлюзу: перший зріз

**Decision**: Agent Router v1.3.0 і Envoy Gateway v1.10.1 з чартів `oci://docker.io/envoyproxy`, контролери в `platform/network/agent-router/`, ресурси шлюзу в `apps/gateway/`, один простір `envoy-gateway-system`. Одна репліка, маршрут за полем `model` без токенів, запасних моделей і черги. Назовні лише в `local`: HTTPRoute на Cilium Gateway `platform`, `chat.localhost`, шлях `/v1`.

**Rationale**: [нотатки v1.3.0](https://github.com/theagentrouter/agent-router/blob/v1.3.0/release-notes/v1.3.0.md) вимагають Envoy Gateway v1.10.0+. CRD Gateway API має одного власника, Cilium: копії з чартів Envoy Gateway вимкнені. Ключі вебхука видає cert-manager, ключі шифрування беруться з готових Secret, бо інакше рендер щоразу інший.

**Alternatives considered**: `gateway-helm` з `crds.enabled` ставить і CRD Gateway API; самопідписаний сертифікат чарта дає дрейф в Argo CD.

**Неперевірене**: робота на живому кластері; CRD Gateway API 1.6.3 (проєкт перевіряє 1.6.1). Черга за відділом і `cache_salt` (T011) не досліджені.

## Amendment 2026-12-30

### One DeepSeek model for code and reasoning

**Decision** (owner): `code` and `reasoning` use DeepSeek V4.1 Flash, checkpoint `DeepSeek-V4.1-Flash-1214`, MIT; `general` uses Qwen4-35B-A3B.

**Rationale**: The reasoning mode of the same checkpoint covers the reasoning route without additional hardware.

**Alternatives considered**: A separate reasoning model.

### Thinking mode

**Decision** (owner): The gateway passes `chat_template_kwargs: {"thinking": <bool>, "reasoning_effort": <value>}` on every request; vLLM 0.31.0 or later. An unset value means thinking is on.

**Not verified**: The behaviour on the pinned vLLM version and checkpoint, the accepted `reasoning_effort` values, and whether Agent Router can add these fields to the request body (T040).

### DeepSeek hardware

**Decision** (owner): The DeepSeek GPU platform is 8 x H200, as in `infra/envs`; one replica occupies the whole server.

**Open**: `serving/prices.yaml` prices the `deepseek` pool as 8 x RTX PRO 6000 in `eu-south1` and lists H200 only in `eu-north1` and `eu-west1`; the fallback variant named under "Неперевірене" becomes the primary one (T043).

### Identical replicas

**Decision** (owner): Replicas are not split by mode; the gateway switches reasoning per request.

**Alternatives considered**: A default mode per replica with overflow. It adds routing rules and constrains scaling.

### DeepSeek for developers only

**Decision** (owner): DeepSeek serves only `developers`; other groups get reasoning from Qwen4-35B-A3B thinking mode; fallback goes only from DeepSeek to Qwen.

**Not verified**: The thinking mode of Qwen4-35B-A3B on the pinned vLLM version and its request parameter (T050).

**Open**: Values of the reasoning limits; how a client asks for reasoning on `general`.

### Semantic cache

**Decision** (owner): Narrow scope, per department, TTL, invalidation on reindex, high similarity threshold, measured before enabling.

**To evaluate**: vLLM Semantic Router as the ready-made component. Its compatibility with Agent Router, its support for per-department separation, exclusions and invalidation are not verified (T044).

**Risk**: The gateway cannot infer from an answer whether restricted documents or personal data were used. The calling service has to mark a request as eligible; without the mark the request bypasses the cache.

### Open after the route decision

- `code` now targets DeepSeek, which supersedes `qwen-code` as its model. The `qwen-code` entry, the `code` pool and the `qwen-shared` fallback to it remain in the contract, schedule, alerts and Datadog; whether to retire the pool or keep it as a fallback is undecided.
