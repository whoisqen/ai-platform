# mcp-servers

MCP-сервери етапу 007: `search`, `graph`, `actions`, `calc`, `infra`. Кожен є окремою програмою в `cmd/`. Інструментів поки немає.

## Перевірка токена

`internal/auth` на кожному запиті перевіряє підпис (лише RS256), видавця, отримувача (`aud`), строк дії та наявність `sub`. Групи беруться лише з поля `groups` перевіреного токена, назви мають точно збігатися з `specs/003-identity-security/contracts/groups.md` (без `/` на початку).

| Відповідь | Коли |
| --- | --- |
| `401 {"error":"unauthenticated"}` | Токен відсутній або не пройшов перевірку |
| `403 {"error":"forbidden"}` | Немає жодної групи з доступом до сервера |

`infra` приймає `developers` і `platform-admins`, решта серверів будь-яку групу з переліку. Права на окремі інструменти перевіряє сам інструмент: особу дає `auth.IdentityFrom(request.Extra.TokenInfo)`.

## Налаштування

| Змінна | Значення |
| --- | --- |
| `MCP_OIDC_ISSUER` | Видавець (`iss`), обов'язкова |
| `MCP_OIDC_JWKS_URL` | Адреса ключів видавця, обов'язкова |
| `MCP_OIDC_AUDIENCE` | Очікуваний отримувач (`aud`), обов'язкова |
| `MCP_LISTEN_ADDR` | Адреса сервера, типово `:8080` |

## Тести

```sh
go test -race ./...
```

Тести піднімають власного видавця з тимчасовими ключами, Keycloak і кластер не потрібні.

## Образ

Один образ `mcp-servers` містить усі програми: `/usr/local/bin/{search,graph,actions,calc,infra}`. `ENTRYPOINT` немає, маніфест обирає сервер через `command`.

```sh
docker build -t mcp-servers:dev apps/mcp-servers
apps/mcp-servers/smoke_test.sh mcp-servers:dev
```

Smoke-тест для кожної програми перевіряє користувача не root, відмову старту без `MCP_OIDC_*` і `401` без токена. У CI його запускає `image.yml`.
