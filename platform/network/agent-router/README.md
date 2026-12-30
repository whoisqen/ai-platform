# Agent Router і Envoy Gateway

Контролери шлюзу моделей: Envoy Gateway v1.10.1 і Agent Router v1.3.0 (колишній Envoy AI Gateway) та їхні CRD. Простір імен: `envoy-gateway-system`. Маршрути й сам Envoy описує `apps/gateway/`.

## Залежить від

- CRD Gateway API v1.6.3 із `platform/network/cilium`: власник один, тут їх не ставлять.
- cert-manager із `platform/network/ingress`: сертифікат мутуючого вебхука. Тому поза `local` шлюз поки не встановлюється.
- Двох Secret з ключем `seed`, яких немає в Git. Створити до встановлення:

```bash
for name in ai-gateway-mcp-seed ai-gateway-file-id-seed; do
  kubectl -n envoy-gateway-system get secret "$name" >/dev/null 2>&1 ||
    openssl rand -hex 32 | tr -d '\n' | kubectl -n envoy-gateway-system create secret generic "$name" --from-file=seed=/dev/stdin
done
```

## Встановлення

Через Argo CD з `ServerSideApply=true`: CRD завеликі для звичайного apply. `helm install` не перевірявся і, ймовірно, перевищить межу Secret релізу в 1 МіБ. Застосунок `apps/gateway` встановлюється після того, як контролер готовий: інакше под Envoy стартує без `extProc`.

## Права й мережа

- Ролі беруться з чартів. Контролер Agent Router читає й змінює `Secret`, `Service`, `Pod` і `Deployment` в усіх просторах: свідоме відхилення від найменших прав.
- Prometheus scrapes the Agent Router sidecar on port 1064 of the Envoy pods through the headless Service `model-gateway-metrics`.
- Lua in `EnvoyExtensionPolicy` is enabled (`enableLua`) for the department label and the file limits of `apps/gateway`. Whoever can create such a policy can run unrestricted code in an Envoy pod: the Lua validation of Envoy Gateway runs in the controller against mocks and is not a runtime sandbox.
- Nothing in the repository enforces who may create it: there is no admission policy, `policies/` is not applied, and the `ai-gateway-controller` role has every verb on `gateway.envoyproxy.io` in all namespaces. No human role grants it; keeping it that way is a convention.
- `GatewayClass` `ai-gateway` accepts Gateways of any namespace, so write access to Gateway and policy objects in any namespace is enough to run such code.
- Дозволені DNS, порт 6443, xDS 18000 від Envoy, 1063 між контролерами та вхід вебхука 9443.

## Перевірка

Без кластера (потрібні мережа та `python3` із PyYAML, наприклад venv із `observability/alerts/tests/requirements.txt`): `mise exec -- tests/gitops/agent_router_test.sh`.

Наживо в `local` перевірено: встановлення через Argo CD з CRD Gateway API 1.6.3, сертифікат вебхука, `extProc` у поді Envoy та маршрути за полем `model`. Заборонні напрямки мережевих політик не перевірялись.
