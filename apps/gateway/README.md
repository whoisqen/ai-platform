# Model gateway

A single Envoy replica managed by Agent Router (`platform/network/agent-router/`). The route is chosen by the `model` field of the request; the list is in `routes.yaml`. Namespace and release: `envoy-gateway-system`, `gateway`.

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
- Keycloak must allow ingress from `envoy-gateway-system` on 8080 (`platform/security/keycloak/`).

## Department label

`metrics.yaml` maps the `groups` claim of the verified token to one department. `chart/templates/lua.yaml` puts it into `x-department` with a Lua filter, and Agent Router turns the header into the metric label `department` (`platform/network/agent-router/values.yaml`). A client value of this header is removed before any filter, in every profile.

- The same policy carries the file limits script (`file-limits/`): Envoy Gateway rejects a second policy on one target.
- The policy must stay attached to the Gateway: Envoy builds the filter chain before Agent Router knows the model, so the catch-all route needs the filter too.
- Several groups: the first match in the `groups` list of `metrics.yaml` wins, closed departments first.
- `platform-admins` and `gpu-operators` are roles: a member of only these has no department.
- A retried request, including a fallback from `deepseek` to `qwen-shared`, has no department: Agent Router v1.3.0 drops headers added after its router filter. Read from the sources, not observed.

Not verified on a live cluster: the filter and the metric label.

## Known limitation

Duplicated `chat_template_kwargs` or `reasoning_effort` keys in the request body survive Agent Router v1.3.0, which rewrites only the first one. A client can change the reasoning mode this way, but not access: the server and the access check stay the same. There is no declarative fix.

## Resilience and load

Rendered only with the token check. One `BackendTrafficPolicy` per model name.

| File | Effect |
| --- | --- |
| `fallback.yaml` | `code` and `reasoning` move from `deepseek` to `qwen-shared` (thinking on) on connect failure, 502 or 503; never the other way |
| `affinity.yaml` | consistent hash on the `x-conversation-id` request header |
| `cache-salt.yaml` | `cache_salt: developers` on `code` and `reasoning`; removed from requests to shared models |
| `limits.yaml` | `reasoning`: concurrent requests (the rest wait); `request`: body up to 200 MiB and 3600 s for a whole answer; values are assumptions |
| `chart/catalog/` | links to `serving/catalog/prod/`: `repetition_detection` of the server on every request and its `thinking_token_budget` on `reasoning` |
| `queue.yaml` | sets the vLLM `priority` of every request, `code` first; the `X-Vllm-Priority` client header is removed |

The model servers provide the rest, set in `serving/catalog/prod/` (checked by render only, not on a GPU):

- `reasoningParser` on `deepseek`, `qwen-shared` and `qwen-closed`: without it vLLM 0.36.0 rejects `thinking_token_budget`.
- `schedulingPolicy: priority` on all three: the vLLM 0.36.0 field description says a non-zero priority is rejected without it (no such check was found in the code, not tested).
- A headless Service for every `vllm` server, so that Envoy sees each replica. Affinity across replicas is not verified on a live cluster, and no client in this repository sends `x-conversation-id` yet.

Limitations:

- `general` and `qwen-closed` serve several departments and have no salt: their prefix cache is shared between departments. A static gateway rule cannot derive a department from the array claim `groups`. The `x-department` header of the label below is set after the route is chosen, so it cannot select a salt as it is; no other path is implemented or tested.
- The repeated JSON key bypass above also applies to `cache_salt`, `priority`, `thinking_token_budget` and `repetition_detection`.
- The concurrency limit counts upstream connections per Envoy replica and is approximate. Waiting counts against the request timeout, so a long queue ends in a timeout error.
- A request is held in memory, so only a few of the largest size fit the 1 GiB limit at once. A request above the retry buffer of Envoy is not expected to be repeated on the fallback model. Neither is verified on a live cluster.
- A conversation longer than the Qwen window fails on fallback; the client has to compact it.

## Traces

`tracing.yaml` is off (`tracing.enabled: false`) until Langfuse is deployed (004 T009). Nothing below is verified on a running gateway or Langfuse.

- Model version: the model name the server answers with (`gen_ai.response.model`). This is the served name of the catalog entry, not a weights revision; two releases differ only if their names do.
- Prompt and index versions: the `x-prompt-version` and `x-index-version` request headers, mapped in `platform/network/agent-router/values.yaml`. No client sends them yet, and the gateway does not check their values.
- `x-conversation-id` becomes `session.id`, the key a rating can be matched on (008 T019).
- Message content capture is off. In the Agent Router v1.3.0 source this also keeps error response bodies out of traces; not checked at runtime, and to be rechecked on upgrade.
- Client-controlled text still reaches traces with capture off: `stop` sequences and the three headers above are copied as sent. Settle this before enabling.
- Enabling needs `enabled: true` in `tracing.yaml`, the Secret `langfuse-gateway` in `envoy-gateway-system` and Langfuse ingress from the Envoy pods.

## Check

Without a cluster: `mise exec -- make test-gateway` (helm, kubeconform) and `mise exec -- tests/gitops/agent_router_test.sh` (also needs kyverno and PyYAML in `python3`).

```bash
curl --cacert .local/local-ca.crt https://chat.localhost:8443/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -d '{"model":"local-chat","messages":[{"role":"user","content":"hi"}]}'
```

Verified live by the request from `tests/e2e/demo_test.sh` (host port 18443) for `local-chat` and `local-simulator`.

Not there yet: two replicas, fair queueing between departments. The token check, the department routes and everything under "Resilience and load" are not verified on a live cluster.

## Layout

The gateway has no own code: only configuration, a chart and this file.

- `routes.yaml`: one route per model; `model` equals the catalog entry name in `serving/catalog/`.
- `auth.yaml`: which groups may call each model name.
- `metrics.yaml`: which token group becomes the department metric label.
- `chart/`: GatewayClass, Gateway, routes, token check and network policy.
- `chart/values-local.yaml`: settings of the `local` profile.
- `file-limits/`: request limits, off until its values file is added ([README](file-limits/README.md)).

The model servers behind the routes are described in [serving/README.md](../../serving/README.md).
