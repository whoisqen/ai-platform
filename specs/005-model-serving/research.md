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

**Checked later**: see the T040 section below.

### DeepSeek hardware

**Decision** (owner): The DeepSeek GPU platform is 8 x H200, as in `infra/envs`; one replica occupies the whole server.

**Resolved (T043)**: `serving/prices.yaml` prices the `deepseek` pool as 8 x H200 in `eu-north1`. H200 and RTX PRO 6000 have no common region; the region is chosen before the first deployment.

### Identical replicas

**Decision** (owner): Replicas are not split by mode; the gateway switches reasoning per request.

**Alternatives considered**: A default mode per replica with overflow. It adds routing rules and constrains scaling.

### DeepSeek for developers only

**Decision** (owner): DeepSeek serves only `developers`; other groups get reasoning from Qwen4-35B-A3B thinking mode; fallback goes only from DeepSeek to Qwen.

**Checked later**: see the T050 section below.

**Open**: Values of the reasoning limits; how a client asks for reasoning on `general`.

### Semantic cache

**Decision** (owner): Narrow scope, per department, TTL, invalidation on reindex, high similarity threshold, measured before enabling.

**To evaluate**: vLLM Semantic Router as the ready-made component. Its compatibility with Agent Router, its support for per-department separation, exclusions and invalidation are not verified (T044).

**Risk**: The gateway cannot infer from an answer whether restricted documents or personal data were used. The calling service has to mark a request as eligible; without the mark the request bypasses the cache.

### Open after the route decision

- `code` now targets DeepSeek, which supersedes `qwen-code` as its model. The `qwen-code` entry, the `code` pool and the `qwen-shared` fallback to it remain in the contract, schedule, alerts and Datadog; whether to retire the pool or keep it as a fallback is undecided.

### Repeated JSON keys at the gateway (T023)

**Decision**: A Lua script of our own in the `models` `EnvoyExtensionPolicy` refuses a request body that repeats a JSON key or exceeds its limits.

**Why own code**: Agent Router v1.3.0 rewrites only the first occurrence of a key, and no declarative setting of it or of Envoy Gateway that rejects repeated keys was found. Limits and measurements are in [the gateway README](../../apps/gateway/README.md).

### Semantic cache: evaluation of vLLM Semantic Router (T044)

Evaluated on 2026-12-31 by reading the sources of [vLLM Semantic Router v0.5.0](https://github.com/vllm-project/semantic-router/tree/v0.5.0) (commit `c7973f0a`, Apache-2.0), [Envoy Gateway v1.10.1](https://github.com/envoyproxy/gateway/tree/v1.10.1) and [Agent Router v1.3.0](https://github.com/envoyproxy/ai-gateway/tree/v1.3.0). Nothing was run.

**Decision**: Use the `response_cache` plugin of the router as an Envoy external processor, on a second, internal gateway behind the model gateway. One listener and one router instance per department. Disabled by default.

```text
client -> gateway "models": token, department and model check, mark
            -> gateway "models-cache", listener of the department: cache router of the department
                 -> Qwen
```

**Why not on the model gateway**:

- Envoy Gateway [orders its filters](https://github.com/envoyproxy/gateway/blob/v1.10.1/internal/xds/translator/httpfilters.go) as JWT, external processor, then RBAC, and a cache hit is answered by the processor. A cached answer would reach the caller before authorization.
- `EnvoyProxy.filterOrder` can move RBAC before the processor. It does not fix the second problem: Agent Router selects the model route after reading the body, when the filter chain is already built. Which per-route processor runs then depends on the headers of the incoming request, which the client controls. This follows from Envoy filter chain creation and was not observed.

With a second hop the model gateway has no cache filter at all. A request reaches the cache only after every filter of the model gateway, RBAC included, has passed it.

**Separation**: a department has its own listener, port, router instance and memory store. The listener is chosen by the model gateway rule, never by a request header. Entries are not shared even if the router's own `scope: tenant` partitioning is wrong.

| Question | What v0.5.0 provides | What the platform adds |
| --- | --- | --- |
| Agent Router | An external processor with an OpenAI request and response | The router is behind a plain HTTPRoute, and a hit returns to Agent Router as an ordinary backend response |
| Similarity | `semantic.match.recall.min_similarity`, a cosine; system prompt, history and parameters must be equal for a semantic hit | 0.95, to be measured (T049) |
| Departments | `scope: tenant` partitions by the `x-authz-tenant-id` header | Separate instances; the model gateway accepts the header only with that group |
| Eligibility | No notion of access-restricted documents | A request mark matched by the model gateway |
| Agent tool calls | Tools only narrow the cache key | A decision that excludes requests with tools or tool results (`conversation` signal) |
| Client controls | `x-vsr-cache-control` and `x-vsr-skip-processing` headers | Removed at the cache gateway, with the `x-authz-*` identity headers |
| TTL | `ttl_seconds` per decision | 3600, an assumption |
| Invalidation | `revision` values are part of the key; the epoch API is per replica and lost on restart | `revision.cache_epoch` carries the index revision |
| False hits | A lexical negation guard for English only | The test set has Ukrainian pairs (T045) |

**Alternatives considered**: An own cache service (rejected: constitution VII). One router for all departments, separated only by `scope: tenant`: fewer processes, but separation then depends on the router and on a request header. `mode: exact` only: paraphrases would miss, which US6 requires; it is the fallback if the thresholds are missed.

**Cost**: One more Envoy and five router processes, each with its embedding model, and one more hop for marked requests.

**Not verified**: Anything on a live cluster; streaming and replayed answers through both gateways; whether the router keeps `chat_template_kwargs` and `priority` when it re-encodes a request; whether Agent Router adds anything to the cache gateway's Envoy; the chart and image of v0.5.0; its embedding model on Ukrainian and its download without internet access; whether the router keeps prompts out of its logs and metrics.

**Open**: The router is not deployed by this repository (chart, pinned images, Kyverno signature policy, its ingress rule). Qwen accepts traffic only from the model gateway, so its catalog entry needs an ingress rule for `models-cache` before the cache is enabled. The stage 007 indexer emits no reindex event, so the index revision is raised by hand. The stage 007 chat does not send the mark yet.

### Queue by department, `cache_salt` and two replicas (T011)

Checked on 2026-12-31 by reading the sources of [Agent Router v1.3.0](https://github.com/envoyproxy/ai-gateway/tree/v1.3.0) (commit `d63bb19f`), [vLLM v0.36.0](https://github.com/vllm-project/vllm/tree/v0.36.0) (commit `770a0d5e`) and [Gateway API Inference Extension v1.6.2](https://github.com/kubernetes-sigs/gateway-api-inference-extension/tree/v1.6.2) (commit `50872e06`). Nothing was run against these sources.

**Queue by department**: Agent Router has none.

- No queue or fairness setting was found in its route API. `QuotaPolicy` is a token quota that refuses with 429, not a queue, and FR-007 excludes quotas.
- The Envoy circuit breaker holds waiting requests (`maxPendingRequests`) with no notion of a department.
- vLLM `priority` orders requests inside one replica by a number (lower first). It is not fair sharing between departments.
- A route can point to an `InferencePool`, but such a rule takes exactly one backend and cannot mix it with `AIServiceBackend`, so the DeepSeek to Qwen fallback would not fit the same rule. Inference Extension v1.6.2 names a fairness header (`x-gateway-inference-fairness-id`); the endpoint picker that would act on it is a further component and was not evaluated.

So FR-009 is not met by configuring Agent Router alone. The choice between an endpoint picker and a separate queue in front of the gateway belongs to T021.

**`cache_salt`**: passes through. Agent Router does not interpret the field: for an OpenAI backend it edits the original request body, so other fields are kept, and `bodyMutation` sets or removes it. vLLM accepts a non-empty string of at most 128 characters without `@`, `/`, `\` or NUL.

**Two replicas**: the model gateway runs two Envoy replicas, preferably on different nodes, with a disruption budget of one. Envoy limits are counted per replica, so twice the `reasoning` concurrency limit can now run (T053).

**Not verified**: scheduling, rollout and conversation affinity with two replicas on a live cluster.

### Thinking mode of Qwen4-35B-A3B (T050)

Checked on 2026-12-31 by reading the sources of [vLLM v0.36.0](https://github.com/vllm-project/vllm/tree/v0.36.0) (commit `770a0d5e`), the pinned version.

**On the server side** (`vllm/renderers/qwen4.py`, `vllm/parser/qwen4.py`, `vllm/config/model.py`):

- For the architecture `Qwen4MoeForConditionalGeneration` vLLM selects the `qwen4` tokenizer mode by itself. The prompt is then built by the checkpoint's own encoder, and a Jinja chat template is refused.
- A request switches the mode with `chat_template_kwargs`. The parser assumes thinking is on by default; the encoder's own default is in the checkpoint. `enable_thinking: false` turns it off; `thinking` is accepted as the same switch and wins over `enable_thinking`.
- Inside `chat_template_kwargs`, `reasoning_effort` `off` or `none` also turns thinking off in the `qwen4` parser, and `none` reaches the encoder as `off`. The top-level request field accepts `none`, not `off`.
- vLLM passes the encoder only the arguments its `apply_chat_template` declares by name. Any other is dropped without an error.

**Gateway**: `routes.yaml` sends `enable_thinking: false` on `general` and `qwen-closed`, `true` with the `x-reasoning: on` header and on fallback from DeepSeek, and removes `reasoning_effort` from the body. These are the switches the server expects, so no change is made.

**Run on 2027-01-02 without a GPU** (closes the checkpoint part above). vLLM 0.36.0 CPU wheel from the GitHub release, transformers 5.27.1, and the files of `Qwen/Qwen4-35B-A3B-FP8` at revision `96ea0a85`, each checked against `serving/weights/sums/`. The bodies that `routes.yaml` renders went through the OpenAI translator and body mutator of Agent Router v1.3.0 (a Go test in a checkout of commit `d63bb19f`), then through vLLM's `ChatCompletionRequest`, renderer and reasoning parser.

- `config.json` names `Qwen4MoeForConditionalGeneration`, and vLLM selects the `qwen4` tokenizer mode for it.
- The encoder declares `enable_thinking` by name. `false` renders `Reasoning effort is set to off.` and ends the prompt with `<think></think>`; the parser returns the output as the answer.
- `true` renders `Reasoning effort is set to high.` and ends with `<think>`; the parser returns the output as reasoning. Fallback from `code` and `reasoning` uses this mode.
- The Qwen4 model class cannot be imported by the CPU build, so one `triton` call was stubbed to let vLLM inspect it. Nothing of the stub takes part in rendering.

**Blocker found**: the encoder is code in the checkpoint (`tokenization_qwen4.Qwen4Tokenizer`), and vLLM loads it only with `--trust-remote-code`, which `serving/chart` does not pass. Without the flag the same request failed with `The qwen4 tokenizer mode requires native chat encoding`. So `qwen-shared` and `qwen-closed` as rendered today cannot answer chat requests. Passing the flag runs code from the model repository inside the server; that is an access decision for the owner and is not made here. The revision is pinned and the files are checksummed. The Jinja template in `tokenizer-compat/` is the other path; its README says that token ids may differ, and it was not run.

**Not verified**: generation with the model weights, on a GPU or elsewhere.

### Thinking mode and effort of DeepSeek-V4.1-Flash-1214 (T040)

Run on 2027-01-02 without a GPU, with the same setup as the T050 run: vLLM 0.36.0 (CPU wheel), Agent Router v1.3.0 code, and `config.json` and the tokenizer files of `deepseek-ai/DeepSeek-V4.1-Flash-1214` at revision `1589ebaa`, checked against `serving/weights/sums/`.

**Request body rewriting**: the translator and `BodyMutator` of Agent Router, given the rendered `bodyMutation`, overwrote a client's `chat_template_kwargs` and `priority`, removed `reasoning_effort` and `chat_template`, replaced the model name and added `repetition_detection`, `cache_salt` and `thinking_token_budget`. vLLM's `ChatCompletionRequest` declares all of these fields. A body that repeats `chat_template_kwargs` keeps the second copy in this rewrite, so the gateway refuses such a body before it (see the section on repeated JSON keys).

**On vLLM**: `config.json` names `DeepseekV41ForCausalLM`, vLLM selects `deepseek_v41` and needs no remote code.

| Route and header | Sent `reasoning_effort` | Rendered `Reasoning Effort` |
| --- | --- | --- |
| `code`, `x-reasoning-effort: low` | `low` | 50 |
| `code` | `high` | 75 |
| `code`, `x-reasoning-effort: xhigh` | `xhigh` | 75 |
| `reasoning` | `max` | 100 |

All four prompts ended with `<think>`, and the parser returned unfinished output as reasoning.

**Finding for the owner**: `xhigh` is accepted but renders the same prompt as `high`, in vLLM and in the checkpoint's `chat_template.jinja`. A `code` client that asks for `xhigh` gets nothing more. vLLM also accepts an integer from 1 to 100; whether to send one instead is a decision against the spec, and it is not made here.

**Not verified**: generation with the model weights, and the rewrite inside a running Envoy.

### Fair queue between departments (T021)

**Decision** (owner): A separate queue service in front of the gateway, not an endpoint picker.

**Component**: Our own Go service, `apps/queue/`. No existing component found satisfies the whole requirement: a bounded queue shared fairly between departments, per-department limits, `code` priority, the department taken from a verified token, streaming pass-through and cancellation.

| Candidate | Why not | Source of the statement |
| --- | --- | --- |
| Envoy circuit breaker and rate limits | Pending requests and limits with no turn taking between departments | T011 above |
| HAProxy queue with `set-priority-class` | Orders waiting requests by class only, which gives strict tiers and no shares between departments | Web search, not run |
| [admitq](https://pypi.org/project/admitq/) 0.1.0 | A Python ASGI middleware, not a service; its authors report no production traffic | Project page, not run |
| [go-llmflow gateway](https://pkg.go.dev/github.com/go-llmflow/gateway) | Replaces a gateway and shares capacity through vLLM `priority` instead of a queue of its own | First part of the project page, not run |
