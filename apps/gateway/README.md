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

There are no tokens or groups yet (T012). In `local`, `https://chat.localhost:8443/v1` answers anyone who can reach the port on `127.0.0.1`. Without `values-local.yaml` there is no external route.

## Check

Without a cluster: `mise exec -- tests/gitops/agent_router_test.sh`.

```bash
curl --cacert .local/local-ca.crt https://chat.localhost:8443/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -d '{"model":"local-chat","messages":[{"role":"user","content":"hi"}]}'
```

Verified live by the request from `tests/e2e/demo_test.sh` (host port 18443) for `local-chat` and `local-simulator`.

Not there yet: two replicas, fair queueing, `cache_salt`, fallback models, department routes.

## Layout

The gateway has no own code: only configuration, a chart and this file.

- `routes.yaml`: one route per model; `model` equals the catalog entry name in `serving/catalog/`.
- `chart/`: GatewayClass, Gateway, routes and network policy.
- `chart/values-local.yaml`: settings of the `local` profile.
- `file-limits/`: request limits, off until its values file is added ([README](file-limits/README.md)).

The model servers behind the routes are described in [serving/README.md](../../serving/README.md).
