# Grafana

Показує панель «Platform state» (004, T005; US1). It also shows "Model gateway: usage and estimated cost" (004, T034; US4). Простір імен `monitoring`, реліз `grafana`.

Чарт `grafana-community/grafana` 15.7.1 (Grafana 13.4.1, distroless), образ за digest, одна репліка, без сховища. Старий репозиторій `grafana/helm-charts` зупинився на 10.x.

## Залежить від

- Prometheus: єдине джерело даних.
- Keycloak (003 T013, T014) і Secret `grafana-oidc`.

Панелі з `observability/dashboards/` підключені посиланнями в `files/` і задаються тільки з Git.

## Вхід

Лише Keycloak (OIDC з PKCE, перевірка підпису ID-токена). Форму входу, Basic, анонімний доступ і локального адміністратора вимкнено. Роль `Viewer` отримує лише група `platform-admins`; решті вхід заборонено. Відсутність активності 15 хвилин і 12 годин загалом завершують сесію.

### Не налаштовано: потрібно до першого запуску

Secret `grafana-oidc` у просторі `monitoring`: без нього под не запуститься. In `prod` `templates/external-secrets.yaml` fills it from OpenBao, path `monitoring/grafana-oidc`; elsewhere it is created outside Git. `token-url`, `api-url` and `jwks-url` use `http://keycloak.keycloak.svc:8080`. Ключі:

| Ключ | Значення |
| --- | --- |
| `secret-key` | випадковий ключ шифрування Grafana |
| `client-secret` | секрет клієнта `grafana` у Keycloak |
| `root-url` | зовнішня адреса Grafana |
| `auth-url`, `token-url`, `api-url`, `jwks-url` | адреси `auth`, `token`, `userinfo`, `certs` realm |

Ще потрібно:

- клієнт `grafana` у `infra/modules/keycloak/` з redirect `<root-url>/login/generic_oauth`, полем `groups`, scope `offline_access` і токеном доступу на 15 хвилин (другий фактор задає Keycloak);
- `prod` (`values-prod.yaml`) adds the route and the gateway rule (`templates/route.yaml`); egress to Keycloak inside the cluster (`keycloak.keycloak.svc:8080`) is allowed, so `token-url`, `api-url` and `jwks-url` must use that address;
- профіль без HTTPS: `cookie_secure` у `values-<профіль>.yaml`.

## Права

Токена API, `Role` і `ClusterRole` немає.

## Вразливості

Перевірено 2026-12-28 за [бюлетенями Grafana](https://grafana.com/security/security-advisories/) і примітками до випусків. 13.4.1 є останнім випуском; примітки 13.4.0 і 13.4.1 називають виправленими CVE-2026-88965, -110329, -111006, -119063, -130388, -130389, -130404 і -142621.

Для трьох записів виправлення в 13.4 не підтверджено. Поточна конфігурація їх не зачіпає:

| CVE | Умова | Тут |
| --- | --- | --- |
| [2026-89048](https://grafana.com/security/security-advisories/cve-2026-89048/) | джерело даних Jaeger; виправленого плагіна немає | Jaeger не підключати |
| [2026-111019](https://grafana.com/security/security-advisories/cve-2026-111019/) | джерело даних Loki, роль Viewer | checked 2026-12-31: no fixed version found, so Loki is not connected (004 T006) |
| [2026-111023](https://grafana.com/security/security-advisories/cve-2026-111023/) | роль Org Admin у file provisioning | адміністраторів немає |

## Перевірка

Без кластера (потрібні `helm`, `kubeconform`, `kyverno`, PyYAML і доступ до репозиторію чарта): `PATH="$(dirname "$(mise which helm)"):$PATH" tests/observability/grafana_test.sh`. Так береться Helm 4.3.3 з `mise.toml`, а `python3` лишається з PyYAML.

Запуск пода з кореневою файловою системою лише для читання, вхід через Keycloak, відкликання доступу за 15 хвилин і показ панелей не перевірено. Kubernetes 1.37 перевірено лише схемами.
