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

## Known limitation

Duplicated `chat_template_kwargs` or `reasoning_effort` keys in the request body survive Agent Router v1.3.0, which rewrites only the first one. A client can change the reasoning mode this way, but not access: the server and the access check stay the same. There is no declarative fix.

## Check

Without a cluster: `mise exec -- make test-gateway` (helm, kubeconform) and `mise exec -- tests/gitops/agent_router_test.sh` (also needs kyverno and PyYAML in `python3`).

```bash
curl --cacert .local/local-ca.crt https://chat.localhost:8443/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -d '{"model":"local-chat","messages":[{"role":"user","content":"hi"}]}'
```

Verified live by the request from `tests/e2e/demo_test.sh` (host port 18443) for `local-chat` and `local-simulator`.

Not there yet: two replicas, fair queueing, `cache_salt`, fallback models. The token check and the department routes are not verified on a live cluster.

## Layout

The gateway has no own code: only configuration, a chart and this file.

- `routes.yaml`: one route per model; `model` equals the catalog entry name in `serving/catalog/`.
- `auth.yaml`: which groups may call each model name.
- `chart/`: GatewayClass, Gateway, routes, token check and network policy.
- `chart/values-local.yaml`: settings of the `local` profile.

The model servers behind the routes are described in [serving/README.md](../../serving/README.md).
