# Шлюз моделей

Одна репліка Envoy під керуванням Agent Router (`platform/network/agent-router/`). Маршрут обирається за полем `model` запиту, перелік у `routes.yaml`. Простір імен і реліз: `envoy-gateway-system`, `gateway`.

```bash
helm template gateway apps/gateway/chart -n envoy-gateway-system -f apps/gateway/chart/values-local.yaml -f apps/gateway/routes.yaml
```

## Залежить від

- Контролерів і CRD з `platform/network/agent-router/`.
- Service моделей із `serving/chart` у просторі `models`; назва дорівнює `name` запису каталогу.
- Дозволу входу в записах моделей, інакше запити не дійдуть:

```yaml
network:
  ingressFrom:
    - namespaceSelector:
        matchLabels: {kubernetes.io/metadata.name: envoy-gateway-system}
      podSelector:
        matchLabels: {gateway.envoyproxy.io/owning-gateway-name: models}
```

- Для входу ззовні: Cilium Gateway `platform` і мітка `ai-platform/gateway-access: "true"` на просторі `envoy-gateway-system`.

## Доступ

Токенів і груп ще немає (T012). У `local` `https://chat.localhost:8443/v1` відповідає будь-кому, хто дістане порт на `127.0.0.1`. Без `values-local.yaml` зовнішнього маршруту немає.

## Перевірка

Без кластера: `mise exec -- tests/gitops/agent_router_test.sh`.

```bash
curl --cacert .local/local-ca.crt https://chat.localhost:8443/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -d '{"model":"local-chat","messages":[{"role":"user","content":"hi"}]}'
```

Наживо перевірено запитом із `tests/e2e/demo_test.sh` (порт хоста 18443) для `local-chat` і `local-simulator`.

Ще немає: двох реплік, справедливої черги, `cache_salt`, запасних моделей, маршрутів відділів.
