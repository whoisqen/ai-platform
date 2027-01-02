# Вхідний шлюз

Cilium Gateway API з одним HTTPS-слухачем `platform` і cert-manager v1.22.0. Простір імен і реліз: `ingress`.

## Залежить від

- CRD Gateway API v1.6.3 із `platform/network/cilium/files/gateway-api.sha256`, встановлених до Cilium.
- Cilium із `gatewayAPI.enabled` (у `local` також `values-local.yaml` цього чарта).

## Адреси local

- Браузер і поди використовують ту саму адресу, для Keycloak `https://keycloak.localhost:8443`.
- Браузер веде `*.localhost` на `127.0.0.1`, тому порт 8443 вузла control plane має бути опублікований на `127.0.0.1:8443`.
- У подах `*.localhost` на Service `cilium-gateway-platform` веде CoreDNS: `files/coredns.yaml`. Це повна заміна `ConfigMap` Talos, її треба звіряти після зміни версії Talos. Файл не входить у шаблони, щоб видалення застосунку не прибрало DNS кластера.
- Деякі клієнти самі вважають `*.localhost` петлею й не питають DNS (наприклад, `curl`): у поді потрібен `--connect-to`.

`scripts/local/up.sh` ставить CRD Gateway API, публікує порт і застосовує `files/coredns.yaml`; сам шлюз і cert-manager розгортає Argo CD. Якщо 8443 на комп'ютері зайнятий, `AIP_GATEWAY_PORT` задає інший порт хоста.

## Сертифікати

У `local` власний CA: `Issuer` selfsigned, сертифікат `local-ca`, далі `gateway` із назвами з `selfSigned.hosts`. Нова назва додається в цей список.

Браузер і кожен клієнт OIDC мають довіряти CA. Експортувати лише сертифікат, ключ не виносити:

```bash
kubectl -n ingress get secret local-ca -o jsonpath='{.data.ca\.crt}' | base64 -d >.local/local-ca.crt
```

Роздача CA подам ще не налаштована.

In `prod` (`values-prod.yaml`) `ClusterIssuer` `public-acme` fills `gateway-tls` through ACME with a DNS-01 challenge: the nodes have private addresses, so no HTTP challenge can reach them. Names come from `certificate.hosts`, one per `HTTPRoute`. The whole issuer is the value `issuer.spec`; a values file that replaces it with another type also sets `acme: null`.

The default solver is Cloudflare and needs `Secret` `acme-dns-token` (key `token`) in namespace `ingress`, created outside Git with a token that may only edit the records of the platform zone. The gateway names resolve to the private addresses of the system nodes in the DNS of the VPN clients.

## Підключення сервісу

- Простір сервісу має мітку `ai-platform/gateway-access: "true"`, сервіс додає свій `HTTPRoute`. Мітку ставить той, хто керує просторами.
- Трафік зі шлюзу має в Cilium ідентичність `ingress`, яку `NetworkPolicy` не описує: потрібна `CiliumNetworkPolicy` з `fromEntities: [ingress]`.

## Встановлення

Через Argo CD: хвилі синхронізації чекають на CRD і вебхук cert-manager. Один `helm install` на порожньому кластері може впасти, бо `Issuer` створюється раніше, ніж відповідає вебхук.

## Права й мережа

- cert-manager та його політики ставляться в `local` і `prod`. Його ролі не додаються до вбудованих `view`, `edit`, `admin`.
- cert-manager за стандартним RBAC чарта читає й змінює `Secret` в усіх просторах. Це свідоме відхилення від найменших прав.
- Дозволені DNS і порт 6443, для вебхука вхід на 10250. In `prod` cert-manager also has port 443 to public addresses for ACME, the DNS provider and DNS over HTTPS.

## Перевірка

Без кластера (потрібна мережа): `mise exec -- tests/gitops/ingress_test.sh`.

Наживо перевірено (`local`, порт хоста 18443, `make demo`): шлюз `platform` у стані `Programmed` із TPROXY у Talos у Docker, видача `local-ca` і `gateway`, HTTPS із перевіркою сертифіката за `local-ca` для `chat.localhost`, відповідь моделі крізь мережеві політики, а з пода `chat.localhost` резолвиться в адресу `cilium-gateway-platform`.

Не перевірено: HTTPS-запит із пода на `*.localhost`, доступ із браузера на порту 8443, назви `keycloak`, `argocd` і `grafana`, заборонні напрямки мережевих політик, профілі поза `local`.
