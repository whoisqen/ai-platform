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

**Resolved (T043)**: `serving/prices.yaml` prices the `deepseek` pool as 8 x H200 in `eu-north1`. H200 and RTX PRO 6000 have no common region; the region is chosen before the first deployment.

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

### Semantic cache: evaluation of vLLM Semantic Router (T044)

Evaluated on 2026-12-30 by reading the documentation and source of [vLLM Semantic Router v0.5.0](https://github.com/vllm-project/semantic-router/tree/v0.5.0) (commit `c7973f0a`, Apache-2.0). Nothing was run.

**Decision**: Use its `response_cache` plugin as an Envoy external processor (`extproc` mode), only behind gateway rules that match eligible `general` requests. The gateway decides eligibility and the department; the router only reads and writes the cache. Disabled by default.

| Question | What v0.5.0 provides | What the platform adds |
| --- | --- | --- |
| Agent Router | A [documented topology](https://github.com/vllm-project/semantic-router/blob/v0.5.0/website/docs/installation/k8s/ai-gateway.md), for Agent Router `v1.0.x` with Envoy Gateway `v1.8.x` | The repository pins Agent Router v1.3.0 and Envoy Gateway v1.10.1: compatibility is not verified |
| Similarity | [`semantic.match.recall.min_similarity`](https://github.com/vllm-project/semantic-router/blob/v0.5.0/website/docs/tutorials/plugin/response-cache.md), a cosine; the upstream high-recall example uses 0.92 | 0.95, to be measured (T049) |
| Departments | `scope: tenant` partitions by the `x-authz-tenant-id` header; with [no identity the cache is off](https://github.com/vllm-project/semantic-router/blob/v0.5.0/src/semantic-router/pkg/extproc/semantic_cache_scope.go) | The gateway accepts the header only if the token has that group |
| Eligibility | No notion of access-restricted documents; request directives only bypass | A request mark matched by the gateway; unmarked requests never reach the router |
| Agent tool calls | Tools only narrow the cache key; tool-call answers are [replayed](https://github.com/vllm-project/semantic-router/blob/v0.5.0/website/docs/tutorials/plugin/response-cache.md) | A decision that excludes requests with tools or tool results, using the [`conversation` signal](https://github.com/vllm-project/semantic-router/blob/v0.5.0/website/docs/tutorials/signal/heuristic/conversation.md) |
| TTL | `ttl_seconds` per decision | 3600, an assumption |
| Invalidation | [Epoch-based API](https://github.com/vllm-project/semantic-router/blob/v0.5.0/website/docs/api/apiserver.md#operate-the-response-cache): per replica and lost on restart; [`revision` values are part of the key](https://github.com/vllm-project/semantic-router/blob/v0.5.0/website/docs/tutorials/plugin/response-cache.md) | `revision.cache_epoch` carries the index revision |
| False hits | A lexical [negation guard](https://github.com/vllm-project/semantic-router/blob/v0.5.0/website/docs/tutorials/global/stores-and-tools.md#negation-guard) that recognizes English only | The test set has Ukrainian pairs; an optional `same_request` judge needs a decision model and is not configured |

**Rationale**: A ready component covers similarity, TTL, partitioning and revisioned keys. Its gaps are all on the request side, where the gateway and a router decision can fail closed.

**Alternatives considered**: An own cache service (rejected: constitution VII). `mode: exact` only: no false hits, but paraphrases would miss, which US6 requires; it is the fallback if the thresholds are missed. The invalidation API as the only mechanism: it does not survive a restart with a persistent store.

**Not verified**: Behaviour on a live cluster; filter order relative to the Agent Router processor; immediate responses and streaming behind Agent Router v1.3.0; the chart and image of v0.5.0 (the upstream guide installs `0.0.0-latest`); quality of its default embedding model (Vela Embedding) on Ukrainian, and its download without internet access; whether the router keeps prompts out of its logs and metrics.

**Blocking finding (review, 2026-12-30)**: In [Envoy Gateway v1.10.1](https://github.com/envoyproxy/gateway/blob/v1.10.1/internal/xds/translator/httpfilters.go) the external processor runs before RBAC, and a router cache hit is answered by the processor. The `SecurityPolicy` authorization therefore does not separate departments for cached answers, and the decision above does not hold until the department is checked before the processor. Read from the sources, not observed. Whether a processor attached only to model-matched rules runs at all behind Agent Router is also not verified.

**Open**: The router is not deployed by this repository (chart, pinned images, Kyverno signature policy, network rules). The stage 007 indexer emits no reindex event, so the index revision is raised by hand. The stage 007 chat does not send the mark yet.
