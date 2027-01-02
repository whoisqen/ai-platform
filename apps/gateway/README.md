# Model gateway

Two Envoy replicas managed by Agent Router (`platform/network/agent-router/`). The route is chosen by the `model` field of the request; the list is in `routes.yaml`. Namespace and release: `envoy-gateway-system`, `gateway`.

```bash
helm template gateway apps/gateway/chart -n envoy-gateway-system -f apps/gateway/chart/values-local.yaml -f apps/gateway/routes.yaml
```

## Depends on

- Controllers and CRDs from `platform/network/agent-router/`.
- Model Services from `serving/chart` in the `models` namespace; the name equals the `name` of the catalog entry.
- Ingress permission in the model entries, otherwise requests do not get through:

```yaml
network:
  ingressFrom:
    - namespaceSelector:
        matchLabels: {kubernetes.io/metadata.name: envoy-gateway-system}
      podSelector:
        matchLabels: {gateway.envoyproxy.io/owning-gateway-name: models}
```

- The gateway pods accept in-cluster connections on 8080 only from pods labelled `ai-platform/job: model-tests` in namespace `model-tests` and, while `auth.enabled` is on, from the LibreChat pods in namespace `librechat` (`chart/templates/network-policy.yaml`).
- For access from outside: the Cilium Gateway `platform` and the `ai-platform/gateway-access: "true"` label on the `envoy-gateway-system` namespace.

## Access

`auth.enabled` (default `true`) checks the Keycloak token on the whole Gateway: issuer, audience `chat` or `agent-api`, and the `groups` claim. The token is read only from the `Authorization: Bearer` header, and a token without `exp` is refused. `auth.yaml` lists which groups may call each model name; everything else is refused.

| Model name | Server | Groups | Mode |
| --- | --- | --- | --- |
| `code` | `deepseek` | `developers` | thinking on, effort `high`; header `x-reasoning-effort: low` or `xhigh` |
| `reasoning` | `deepseek` | `developers` | thinking on, effort `max` |
| `general` | `qwen-shared` | `developers`, `product`, `support`, `sales`, `marketing`, `platform-admins` | thinking off; header `x-reasoning: on` |
| `qwen-closed` | `qwen-closed` | `hr`, `accounting`, `management` | as `general` |

Only `POST /v1/chat/completions` is open. A member of `hr`, `accounting` or `management` gets only `qwen-closed`, whatever other groups they have.

The gateway overwrites `chat_template_kwargs` and removes `reasoning_effort` and `chat_template` from the request body. The mode is selected only by headers, never by the body.

In `local` the check is off (there is no token flow yet): only the models of `routes` are served, to anyone who can reach the port on `127.0.0.1`, and the department routes are not rendered.

Limitations:

- `general` cannot pick the closed pool by group: `claimToHeaders` of Envoy Gateway does not support the array claim `groups`. Closed departments call `qwen-closed`.
- With the check on, the cluster clients of the gateway are the model test jobs and the `librechat` pods (`librechat` namespace) on 8080; with it off only the model test jobs. The canary release (`canary.yaml`) admits the same test jobs.
- Keycloak must allow ingress from `envoy-gateway-system` on 8080 (`platform/security/keycloak/`).

## Department label

`metrics.yaml` maps the `groups` claim of the verified token to one department. `chart/templates/lua.yaml` puts it into `x-department` with a Lua filter, and Agent Router turns the header into the metric label `department` (`platform/network/agent-router/values.yaml`). A client value of this header is removed before any filter, in every profile.

- The same policy carries `unique-keys.lua` and the file limits script (`file-limits/`): Envoy Gateway rejects a second policy on one target.
- The policy must stay attached to the Gateway: Envoy builds the filter chain before Agent Router knows the model, so the catch-all route needs the filter too.
- Several groups: the first match in the `groups` list of `metrics.yaml` wins, closed departments first.
- `platform-admins` and `gpu-operators` are roles: a member of only these has no department.
- A retried request, including a fallback from `deepseek` to `qwen-shared`, has no department label (its cache salt stays): Agent Router v1.3.0 drops headers added after its router filter. Read from the sources, not observed.

Not verified on a live cluster: the filter and the metric label.

## Repeated JSON keys

Agent Router v1.3.0 rewrites only the first occurrence of a key, so a repeated `cache_salt`, `priority`, `thinking_token_budget`, `repetition_detection`, `chat_template_kwargs`, `reasoning_effort`, `chat_template` or `model` kept the client's later value; with `cache_salt` a user of the shared pool could name the cache namespace of the closed departments. There is no declarative fix: `unique-keys.lua`, in the `models` `EnvoyExtensionPolicy` of every profile, refuses such a request.

| Request | Answer |
| --- | --- |
| a key repeated in one object, at any depth, compared after decoding escapes | 400 |
| a body that is not one strict JSON object (also a BOM, UTF-16, trailing data or an empty `POST`) | 400 |
| more than 128 nested levels or 1,000,000 values, or a key over 64 KiB | 400 |
| more than 100,000 keys or 8 MiB of key text in the whole body | 400 |
| `Content-Encoding` other than `identity` | 415 |
| an error inside the script | 400 |

- Only `GET`, `HEAD` and `OPTIONS` may come without a body.
- Keys are case-sensitive: `Cache_salt` and `cache_salt` are two keys.
- UTF-8 is checked in keys, not inside string values.
- The totals are far above a chat request: 128 tools with 100 parameters each take about 50,000 keys.
- The scan blocks one of the two Envoy workers. For a body of 185 to 199 MiB it took about 3 s for one plain string and about 7 s when every second character starts an escape (newlines, quotes); a security review measured up to 11 s on escape-heavy text. Measured in the pinned Envoy image without load.
- Memory, in that image with 1 GiB and two workers, after repeated requests of about 199 MiB, two at a time: up to 515 MiB with the script at its key totals, 417 to 446 MiB without them. Concurrent requests of the largest size still exhaust the limit: in one-off runs four survived, five with the heaviest keys did not, and six did not even with a script that only buffers the body. `file-limits/` needs far more, see its README.
- `make test-gateway-unique-keys` (needs Docker) runs the script in that image with a fixed reply instead of a model. Not verified: the policy in Envoy Gateway on a live cluster, including its validation of the script, the order relative to the Agent Router filters and the body that reaches a model server.

## Resilience and load

Rendered only with the token check. One `BackendTrafficPolicy` per model name.

| File | Effect |
| --- | --- |
| `fallback.yaml` | `code` and `reasoning` move from `deepseek` to `qwen-shared` (thinking on) on connect failure, 502 or 503; never the other way |
| `night-routes.yaml` | `qwen-closed` moves to `qwen-shared` when its pool is not serving; the department salt stays |
| `affinity.yaml` | consistent hash on the `x-conversation-id` request header |
| `cache-salt.yaml` | `cache_salt: developers` on `code` and `reasoning`; the department of the token on `general` and `qwen-closed` ([below](#cache-salt-by-department)) |
| `limits.yaml` | `reasoning`: concurrent requests (the rest wait); `request`: body up to 200 MiB and 3600 s for a whole answer; values are assumptions |
| `chart/catalog/` | links to `serving/catalog/prod/`: `repetition_detection` of the server on every request and its `thinking_token_budget` on `reasoning` |
| `queue.yaml` | sets the vLLM `priority` of every request, `code` first; the `X-Vllm-Priority` client header is removed |

The model servers provide the rest, set in `serving/catalog/prod/` (checked by render only, not on a GPU):

- `reasoningParser` on `deepseek`, `qwen-shared` and `qwen-closed`: without it vLLM 0.36.0 rejects `thinking_token_budget`.
- `schedulingPolicy: priority` on all three: the vLLM 0.36.0 field description says a non-zero priority is rejected without it (no such check was found in the code, not tested).
- A headless Service for every `vllm` server, so that Envoy sees each replica. Affinity across replicas is not verified on a live cluster, and the `x-conversation-id` that the chat sends is not verified on a running chat.

Limitations:

- `platform-admins` alone has no department and uses the salt `no-department-general`, shared by all such callers. A failure of the department script would put everyone into that salt (`no-department-qwen-closed` on the closed route).
- The fields set by the gateway rely on the filter of [Repeated JSON keys](#repeated-json-keys); without it a client's repeated key overrides them.
- The concurrency limit counts upstream connections per Envoy replica and is approximate: with two replicas up to twice `maxConcurrent` requests of `reasoning` can run. Waiting counts against the request timeout, so a long queue ends in a timeout error.
- A request is held in memory, so only a few of the largest size fit the 1 GiB limit at once. A request above the retry buffer of Envoy is not expected to be repeated on the fallback model. Neither is verified on a live cluster.
- A conversation longer than the Qwen window fails on fallback; the client has to compact it.

## Cache salt by department

`general` and `qwen-closed` serve several departments, so each department has its own route rules (005 T023, FR-005). They match the `x-department` header of the [label below](#department-label) and set `cache_salt` to the department name, also on the night replacement and on the semantic cache rules.

- The header is added by Lua after Agent Router has read the model name; Envoy then chooses the route again. A client value is removed on arrival.
- The department is the first match in the `groups` list of `metrics.yaml`, so an employee of two departments uses one of their two caches.
- The chart refuses to render if a group of a shared model is neither a department nor an ignored role in `metrics.yaml`.
- An `AIGatewayRoute` holds at most 15 rules: `models` has the developer routes, `models-general` and `models-qwen-closed` the department ones.
- The warmup of `serving/warmup/` sends no salt on shared models, so it does not fill the department caches.

`make test-gateway-runtime` proves this with Docker in Agent Router standalone mode: the rendered chart, real tokens and a fake model server (`tests/gateway/runtime_test.py`), which also checks that closing the client connection closes the upstream request. Limits of that test: Envoy Gateway v1.10.0 instead of the controller of the cluster (the same Envoy 1.40.2), Lua switched on by editing the binary, and no `BackendTrafficPolicy`, so retry, fallback and affinity are not covered. Not verified: a live cluster, and that vLLM stops generating when the connection closes.

## Traces

`tracing.yaml` is off (`tracing.enabled: false`) until Langfuse is deployed (004 T009). Nothing below is verified on a running gateway or Langfuse.

- Model version: the model name the server answers with (`gen_ai.response.model`). This is the served name of the catalog entry, not a weights revision; two releases differ only if their names do.
- Prompt and index versions: the `x-prompt-version` and `x-index-version` request headers, mapped in `platform/network/agent-router/values.yaml`. No client sends them yet, and the gateway does not check their values.
- `x-conversation-id` becomes `session.id`, the key a rating can be matched on (008 T019).
- Message content capture is off. In the Agent Router v1.3.0 source this also keeps error response bodies out of traces; not checked at runtime, and to be rechecked on upgrade.
- Client-controlled text still reaches traces with capture off: `stop` sequences, the request model name, the `conversation` id of `/v1/responses`, the embeddings `encoding_format`, the three headers above and the W3C `tracestate` header (sent with a valid `traceparent`) are copied as sent. So is a client-chosen request id: vLLM 0.36.0 builds the response id (`gen_ai.response.id`) from the `request_id` body field or the `X-Request-Id` header. Settle this before enabling.
- The chart refuses to render tracing unless `env` selects `gen_ai` and turns message content capture off.
- Enabling needs `enabled: true` in `tracing.yaml`, the Secret `langfuse-gateway` in `envoy-gateway-system` and Langfuse ingress from the Envoy pods.

## Semantic cache

Off by default (`semantic-cache.yaml`, decision in [research.md](../../specs/005-model-serving/research.md)). It may be enabled only with a passing report in `docs/verification/semantic-cache.md` (005 T049). With `enabled: true` and the token check on, the chart adds:

- on the gateway `models`, the route `models-semantic-cache`: `general` requests with `x-semantic-cache: eligible` and `x-authz-tenant-id: <department>`;
- authorization that accepts a department value only from a token with that group; another department gets 403;
- an internal gateway `models-cache` (ClusterIP, reachable only from the Envoy of `models`) with one listener per department;
- behind each listener, the department's own vLLM Semantic Router v0.5.0, which answers from its cache, and then Qwen;
- one router configuration per department, the ConfigMap `semantic-cache/semantic-cache-router-<department>`: threshold 0.95 and TTL 3600 seconds (assumptions), entries in memory.

**Access before cache**: the gateway `models` has no cache processor. A request leaves it only after the token, department and model checks, whatever the order of its filters. Departments share no listener, router or memory.

A request with `x-reasoning: on`, without the mark or without the department goes to the model directly, and the router does not cache requests with tools or tool results. If the router or the cache gateway fails, `models` retries the model directly.

**Invalidation on reindex**: `indexRevision` in `semantic-cache.yaml` is part of every cache key. Change it, sync and check that the routers loaded it whenever the document index is rebuilt (a new embedding model, collection or source list). This is a manual step: the indexer emits no reindex event. `indexer versions switch` and `rollback` ([indexer](../indexer/README.md#index-versions)) also change the index that search reads: after either one set a value that was not used before. Ordinary document updates do not change it; such entries live until their TTL.

The calling service sets both headers. It must send the mark only when the answer uses no access-restricted document and no personal data: the gateway cannot tell. A client with a valid token can set them too, which affects only the cache of its own department. The stage 007 chat does not send them yet, so every request bypasses the cache.

Also check on a live router before enabling: questions longer than the embedding model window must not match by their prefix, and a client of the department can steer an answer that a similar question of a colleague then receives.

Before enabling: deploy the routers (chart, pinned images, signature policy, ingress from `models-cache` only) and let Qwen accept `models-cache` in its catalog `network.ingressFrom`. Neither is done. Nothing here ran against a router or a live cluster; see the unverified list in research.md. Traffic between the gateways and the routers is not encrypted.

## Pools that are off

`qwen-closed` requests go to `qwen-shared` when the closed pool has no healthy replica, at night or during an outage. The same retry and passive health check as the `deepseek` fallback apply, so connect failures and repeated 502 or 503 also move requests. Department members keep the same access rules and their own cache salt.

- `deepseek` uses `fallback.yaml` day and night. There is no code pool (`qwen-code`) in the catalog yet, so it has no daytime replacement by that pool and no route of its own.
- `local` renders no department routes. Not verified on a live cluster, including the switch with zero endpoints.

## Demand for a stopped model

`metrics.yaml` counts, from the gateway metrics in Prometheus, the successful requests of the last 2 minutes for `code` and `reasoning`, including those the fallback answered. Passed to `serving/chart` as a values file, it adds a KEDA trigger that starts `deepseek` from zero and keeps it awake; the 30 minute cooldown of the chart then applies.

- A request is counted when it finishes, so a long first generation starts the model late.
- After a Prometheus gap of more than 2 minutes the whole counter counts once and may start the model without new requests.
- No Application passes this file yet: `clusters/prod/apps/deepseek.yaml` passes neither it nor `serving/schedule.yaml` and does not enable autoscaling. Not verified on a live cluster.

## Check

Without a cluster: `mise exec -- make test-gateway` (helm, kubeconform), `mise exec -- make test-gateway-runtime` (helm, Docker, openssl; pulls the pinned `ai-gateway-cli` and Python images) and `mise exec -- tests/gitops/agent_router_test.sh` (also needs kyverno and PyYAML in `python3`).

```bash
curl --cacert .local/local-ca.crt https://chat.localhost:8443/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -d '{"model":"local-chat","messages":[{"role":"user","content":"hi"}]}'
```

Verified live by the request from `tests/e2e/demo_test.sh` (host port 18443) for `local-chat` and `local-simulator`.

Two replicas run in every profile, on different nodes where possible, with a disruption budget of one; not verified on a live cluster. Not there yet: fair queueing between departments ([research.md](../../specs/005-model-serving/research.md), T011). The token check, the department routes and everything under "Resilience and load" are not verified on a live cluster.

## Layout

The only own code of the gateway is the Lua in its policy; the rest is configuration, a chart and this file.

- `routes.yaml`: one route per model; `model` equals the catalog entry name in `serving/catalog/`.
- `auth.yaml`: which groups may call each model name.
- `metrics.yaml`: which token group becomes the department metric label, and which requests wake a stopped model.
- `night-routes.yaml`: the server that replaces a switched-off pool.
- `chart/`: GatewayClass, Gateway, routes, token check and network policy.
- `chart/values-local.yaml`: settings of the `local` profile.
- `unique-keys.lua`: refuses repeated JSON keys ([above](#repeated-json-keys)).
- `file-limits/`: request limits, off until its values file is added ([README](file-limits/README.md)).

The model servers behind the routes are described in [serving/README.md](../../serving/README.md).
