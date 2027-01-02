# mcp-servers

MCP-сервери етапу 007: `search`, `graph`, `actions`, `calc`, `infra`. Кожен є окремою програмою в `cmd/`. Tools exist in `calc`, `search`, `graph`, `actions` (imitations only) and `infra`. Програма `audit` веде журнал дій агента (не є MCP-сервером).

## Перевірка токена

`internal/auth` на кожному запиті перевіряє підпис (лише RS256), видавця, отримувача (`aud`), строк дії та наявність `sub`. Групи беруться лише з поля `groups` перевіреного токена, назви мають точно збігатися з `specs/003-identity-security/contracts/groups.md` (без `/` на початку).

| Відповідь | Коли |
| --- | --- |
| `401 {"error":"unauthenticated"}` | Токен відсутній або не пройшов перевірку |
| `403 {"error":"forbidden"}` | Немає жодної групи з доступом до сервера |

`infra` приймає `developers` і `platform-admins`, решта серверів будь-яку групу з переліку. Права на окремі інструменти перевіряє сам інструмент: особу дає `auth.IdentityFrom(request.Extra.TokenInfo)`.

## search tool

`search_docs` takes `query` (up to 4000 bytes) and `limit` (5 by default, 20 at most) and returns `mode` and `fragments` with `text`, `heading`, `source`, `path`, `date`, `link` and `stale`. Groups come only from the verified token; other arguments, such as `groups`, are ignored. The group filter is part of every Qdrant query branch, and the groups of every returned chunk are checked again before the reranker sees it. Chat uploads are read from their own collection, filtered by the token subject and the expiry instead of groups; if that collection fails, company documents are still returned.

`mode` is `hybrid` (embeddings and keyword terms fused, then reranked) or `keywords`, used when the embedding model or the reranker is not configured or does not answer within 3 seconds. Keyword terms are words cut to 6 characters, a simple substitute for stemming (`internal/search/lexical.go`, a copy of the indexer's tokenizer). Errors: `invalid_query`, `unavailable`.

| Variable | Meaning |
| --- | --- |
| `QDRANT_URL`, `QDRANT_API_KEY` | Index; a read-only key is enough. Without the URL the tool answers `unavailable` |
| `QDRANT_COLLECTION` | Default `documents` |
| `QDRANT_CANDIDATE_COLLECTION`, `MCP_SEARCH_CANARY_SHARE` | Index in canary (008 T010) and its percent of conversations: empty, `0`, `10` or `100`; other values stop the server. The conversation comes from the `x-conversation-id` header, by the same rule as the gateway. The automatic rollback does not change this share; set it to `0` by hand. A missing candidate collection returns no document fragments |
| `EMBEDDINGS_URL`, `EMBEDDINGS_API_KEY` | OpenAI-compatible endpoint without `/v1/embeddings` |
| `EMBEDDINGS_MODEL`, `EMBEDDINGS_MODEL_VERSION` | Must equal the indexer's values, otherwise only words match |
| `RERANK_URL`, `RERANK_API_KEY`, `RERANK_MODEL` | Endpoint with `/v1/rerank`, without that suffix |
| `QDRANT_UPLOADS_COLLECTION` | Temporary index of chat uploads (`apps/indexer`); unset leaves it out |
| `QDRANT_SUMMARIES_COLLECTION` | Nightly summaries (`apps/indexer`), filtered by groups like documents; unset leaves them out |
| `MCP_SEARCH_LINKS` | JSON object, source name to base URL; a source without it has no `link` |

`make test-search-qdrant` (needs Docker) writes with the indexer and reads with search against a real Qdrant.

## query_graph tool

`query_graph` takes `entity` (a name, case-insensitive, or an id such as `service:billing-api`), `relation` (`calls`, `about` or `for`; all by default) and `depth` (1 by default, 3 at most). It returns what depends on or refers to the entity: `nodes` with `owner` and `distance`, `relations` (`from` calls `to`), `owners` and `truncated`. It does not list what the entity itself depends on.

Groups come only from the verified token. Closed nodes and links are not shown, not counted and not passed through; a closed entity answers `not_found` like a missing one. Every row is checked again in the server. An answer holds 200 nodes at most. Errors: `not_found`, `invalid_query`, `unavailable`.

| Variable | Meaning |
| --- | --- |
| `NEO4J_URL` | HTTP address; without it the tool answers `unavailable` |
| `NEO4J_USER`, `NEO4J_PASSWORD` | Required with the URL |

`make test-graph` (needs Docker) builds a graph with the indexer in a real Neo4j and reads it through this server.

## actions tools

`draft_action` (`system`, `action`, `fields`) returns `code`, the draft and `expires`, and changes nothing. `confirm_action` (`code`) returns `system`, `id` and `author`, the `sub` of the verified token.

| Action | Fields | Groups in the imitation |
| --- | --- | --- |
| `jira.create_issue` | `project`, `summary`, optional `description` | `product`, `support`, `management` |
| `crm.add_note` | `customer`, `note` | `sales`, `management` |
| `helpdesk.reply` | `ticket`, `text` | `product`, `support` |

The code alone writes nothing, because the model sees it. `confirm_action` answers with an MCP elicitation that shows the draft to the employee, and writes only when the client sends back `accept` with the request state of that dialog. Neither can be passed as a tool argument. A client without elicitation cannot write: with protocol `2026-07-28` it gets `input_required` it cannot answer, with an older protocol the stateless server refuses the call. This holds only while the chat client shows the dialog to the employee and never answers it by itself.

A draft belongs to its author, lives 15 minutes, can be written once, and an employee has at most 20 at a time. Rights are checked when drafting and again when confirming. Errors: `invalid_action`, `forbidden`, `not_found`, `too_many_drafts`, `confirmation_required`, `unavailable`.

The imitations of Jira, CRM and helpdesk live in memory, together with the drafts: one replica, and a restart drops both. They exist only with `MCP_ACTIONS_IMITATIONS=1`; otherwise every draft is `unavailable`. The group table is an assumption for the imitation; real rights come with the employee's OAuth consent (T042).

Not verified: LibreChat 0.8.7 with this dialog, and a cluster. `make test-actions` runs the server with a test issuer.

## Employee consent (OAuth)

`internal/oauth` (T042) is the per-employee consent to `jira`, `crm` and `helpdesk`: authorization code with PKCE (S256). `Start` returns the address for the verified subject, `Callback` handles the return, `Client` calls the system's API as that employee, `Forget` deletes the stored token. A state is random, single-use, lives 10 minutes and works only for the subject that started it; an employee has at most 5 pending. The token is added inside the package, only to requests under the system's API address, without following redirects. Tokens, codes and provider replies are not logged or returned.

No program uses it yet: `actions` still writes to imitations. Open before it can:

- Provider addresses, client ids, scopes and secrets of the real systems (configuration, none invented).
- Where tokens are kept (`Store` has no implementation) and how they are encrypted.
- How the callback learns who the browser's employee is (`Callback` requires such a function). Without it a consent link sent to another person would bind their account.
- How the link reaches the employee from the chat, and the `consent_required` code, which `contracts/mcp-tools.md` does not list.
- Pending consents are in memory: one replica. `Forget` does not revoke the token at the provider.

## calc tools

Code does the arithmetic, not the model. Fractions are exact; a result that does not terminate is rounded to 12 places and has `exact: false`.

| Tool | Arguments | Response |
| --- | --- | --- |
| `calculate` | `expression`: `+ - * / ( )`, `sum`, `avg`, `min`, `max`, `abs`, `round(x, places)`, `pow(x, n)` | `result`, `exact`, `inputs` |
| `read_table` | `file`: name of a `.csv` or `.xlsx` file; `query`: optional | sheets, row counts, sum, minimum, maximum and average per column, groups |

`query` is a list of clauses separated by `;`: `sheet=Name`, `columns=A,B`, `where=Column>=10` (`= != > >= < <=`, repeatable), `group=Column`. Ordering comparisons take numbers only. Column names containing `;` or `,` cannot be used in `query`.

### What is counted

- The first non-empty row is the header. Cells that are not numbers are left out of the totals and counted in `skipped`.
- `unreadable_rows` counts rows where a numeric `where=` met a value that is not a number. `ignored_cells` counts values to the right of the header.
- CSV must be UTF-8, with `,`, `;` or tab as the delimiter. A file whose first line has no delimiter is one column.
- Decimal commas: in a `;` file the comma is always decimal, and `1.234` is ambiguous (skipped). In tab and one-column files `2,5` is read and `1,234` is skipped. In a `,` file a comma is never decimal. In `.xlsx` only number cells are summed; a text cell such as `2,5` is skipped.
- In `.xlsx` a number counts only when its displayed text agrees with the stored value, so dates, booleans and hidden or abbreviated values are `skipped`.
- A workbook with a formula that has no saved value is rejected. Some writers save a placeholder `0` for a formula they have not computed; it cannot be told apart from a real zero.
- `.xls` and password-protected workbooks are not read.

### Limits

| Limit | Value |
| --- | --- |
| File | 100 MB |
| Columns | 200; a value further right rejects the file |
| CSV record | 1 MB |
| Groups | 100, and at most 2000 cells in all groups |
| Sheet names returned | 50 (`sheet_count` has the total) |
| `.xlsx` unpacked | 1 GB; 2000 parts |
| `.xlsx` part other than a worksheet or shared strings (including images) | 4 MB, 32 MB together |
| `.xlsx` string | 256 KB; 6 million tags in shared strings |
| `.xlsx` structure | rows and cells in ascending order, no XML comments |
| One read | 2 minutes, one file at a time; it stops when the client disconnects |

### Files and access

`read_table` reads only `$MCP_CALC_FILES_DIR/<hex SHA-256 of sub>/<file>` (`calc.OwnerDir`). `sub` comes from the verified token. Another owner's file, a missing file, a link and a path all answer `not_found`. Whoever accepts an upload writes it there (not implemented yet). Without `MCP_CALC_FILES_DIR`, `calculate` works and `read_table` answers `not_found`.

The manifest needs a read-only files volume, a writable `/tmp` (`emptyDir`, 2 GiB: up to 1 GiB of unpacked parts plus a copy of the shared strings; without it `.xlsx` answers `unavailable`) and a 1.5 GiB memory limit. Parts over 64 KiB are unpacked to `/tmp`. Measured peak memory and time on a busy developer machine, under a 1.5 GiB cgroup cap:

| File | Peak memory | Time |
| --- | --- | --- |
| `.xlsx` 75 MB, a million rows, shared strings, 4 MB of styles | 421 MB | 24 s |
| `.xlsx` 67 MB, 1000 sheets of 0.9 MB, 4 MB of styles | 321 MB | 48 s |
| `.xlsx` 1900 sheets under 64 KiB, 4 MB of styles | 592 MB | 4 s |
| `.xlsx` with shared strings at the tag limit | 704 MB | 9 s |
| CSV 99 MB, 3.2 million rows | 24 MB | 12 s |

## infra tools

Read only: every request to a backend is a GET. Groups `developers` and `platform-admins` (server check).

| Tool | Arguments | Response |
| --- | --- | --- |
| `infra_state` | `environment`, `kind`, optional `name` | Kubernetes resources of `agent-read` (`platform/security/agent-access/role.yaml`), Argo CD `applications`, OpenTofu `resources` |
| `infra_logs` | `environment`, `service`, optional `since` (1h, 24h at most) | Last 200 lines per container of at most 5 pods labelled `app.kubernetes.io/name=<service>`, masked by `redact` |
| `infra_metrics` | `environment`, `service`, optional `since` | Datadog, or Prometheus where no Datadog is configured: metrics and alerts |

Only listed fields leave the server: no environment variables, commands, annotations, Helm values, state outputs or other state attributes. Masking is by pattern and best effort. Errors: `not_found`, `invalid_query`, `unavailable`. Each call is logged with the subject, tool, environment and target.

`MCP_INFRA_CONFIG` names a JSON file; without it every call answers `not_found`. Credentials are files, sent over HTTPS only (plain HTTP is accepted on loopback or without a credential).

```json
{"environments": {"local": {
  "kubernetes": {"url": "https://kubernetes.default.svc", "tokenFile": "...", "caFile": "..."},
  "argocd": {"url": "https://argocd-server.argocd.svc", "tokenFile": "...", "caFile": "..."},
  "prometheus": {"url": "http://prometheus.monitoring.svc:9090"},
  "tofuStateFiles": ["/var/lib/infra/services.json"]
}}}
```

Another environment uses `"datadog": {"url", "apiKeyFile", "appKeyFile", "cluster"}` instead of `prometheus`. `tofuStateFiles` are `tofu show -json` exports: the server holds no state keys, but an export contains secrets and needs the protection of the state itself.

Not built: the manifests, service account and `ClusterRoleBinding`, a read-only Argo CD account, the job that exports the state, and network rules (Prometheus does not accept these pods). Not verified against real Kubernetes, Argo CD, Datadog or Prometheus; the Datadog tags `kube_app_name` and `service` are assumptions. Local Prometheus has no CPU or memory metrics.

## Masking secrets in logs

`internal/redact` provides `redact.Text`, which replaces passwords, tokens, keys, cookies and URL credentials with `[REDACTED]`, including ones inside shell commands and URLs. `infra_logs` (T034) must pass the whole log text through it before returning it: a private key spans several lines. Masking is by pattern and best effort, so a secret with no recognisable name, shape or command around it is not found.

## Coding agent action log

`audit` implements FR-012 to FR-017. The OpenCode plugin (`apps/agent/plugins/action-log/`) reports to the relay, the relay delivers to the collector, the collector inserts into PostgreSQL.

| Mode | Runs as | Settings |
| --- | --- | --- |
| `collector` (default) | service outside the agent | `MCP_OIDC_*`, `AUDIT_RELAY_SUBJECT`, `AUDIT_DATABASE_URL` (login in role `audit_writer`) |
| `relay` | separate container next to the agent, with its own queue volume | `MCP_OIDC_*`, `AUDIT_COLLECTOR_URL`, `AUDIT_TOKEN_FILE` (relay's own credential), `AUDIT_QUEUE_DIR`, `AUDIT_QUEUE_MAX` (1000), `AUDIT_FLUSH_INTERVAL` (10s), `MCP_LISTEN_ADDR` (`127.0.0.1:8090`) |
| `migrate` | one-off job, table owner with `CREATEROLE` | `AUDIT_DATABASE_URL` |
| `archive` | daily job | `AUDIT_DATABASE_URL` (login in role `audit_archiver`), `AUDIT_S3_ENDPOINT`, `AUDIT_S3_BUCKET`, `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, `AWS_REGION` |

- The starter is the `sub` of the user token the relay verified (group `developers` or `platform-admins`). The token is not stored; the relay delivers with its own credential. One relay and queue serve one agent container.
- Every action gets a `started` record and then `succeeded`, `failed` or `denied`, linked by `call_id`. Nothing is updated.
- Commands keep their shape only: heredocs, inline scripts, `echo` and `printf` arguments, request bodies, messages, comments and quoted text with spaces are replaced by `[REMOVED]`, then `redact.Text` masks each command on its own. From a `<<` that is not certainly a terminated heredoc, an open quote or a heredoc inside a quoted substitution, only known command and subcommand names are kept (an unknown program shows as `[REMOVED]`). A short unquoted value of an unknown command is not recognised as content. A target over 1000 characters keeps its start and then each distinct command once; if those do not fit either, only the distinct command names follow and `[TRUNCATED]` marks the loss.
- While the collector is down, a change or command needs room for its record and its outcome. Reads are queued only in the first half of the queue and are never blocked, so a read can be missing from the log after a long outage. A blocked action leaves no record.
- The archive job drops a day older than 30 days after its upload is read back, and removes every version of an object 355 days after the day of the action. The daily CronJob is the chart `platform/data/audit-archive`, which no profile installs yet; until one does, nothing runs the job. The lifecycle rule for `audit/` in `infra/modules/storage/retention.tf` (expiration 320 days, noncurrent 7) is the backstop, also in case the job's account may not delete.

## Налаштування

| Змінна | Значення |
| --- | --- |
| `MCP_OIDC_ISSUER` | Видавець (`iss`), обов'язкова |
| `MCP_OIDC_JWKS_URL` | Адреса ключів видавця, обов'язкова |
| `MCP_OIDC_AUDIENCE` | Очікуваний отримувач (`aud`), обов'язкова |
| `MCP_LISTEN_ADDR` | Адреса сервера, типово `:8080` |
| `MCP_CALC_FILES_DIR` | Каталог завантажених таблиць, лише для `calc` |
| `MCP_ACTIONS_IMITATIONS` | `1` turns on the imitations, only for `actions` |

## Network

`network-policy.yaml` covers `search`, `graph`, `calc`, `actions`, `infra` and the `audit` collector in namespace `mcp` (pod label `app.kubernetes.io/name: mcp-<name>`). The local chart applies it and adds the embedding server for `search`.

- `search` and `calc` accept the chat on 8080, and `search` also the model test jobs (`model-tests`); nothing reaches `graph`, `actions`, `infra` or `audit`, which have no configured client in the cluster.
- All six reach DNS and Keycloak; `search` also Qdrant, `graph` also Neo4j.
- Closed until they have a deployment or an address: the reranker endpoint of `search`, the API server, Argo CD and Prometheus of `infra`, and the database of `audit`.

## Тести

```sh
go test -race ./...
```

Тести піднімають власного видавця з тимчасовими ключами, Keycloak і кластер не потрібні.

## Образ

Один образ `mcp-servers` містить усі програми: `/usr/local/bin/{search,graph,actions,calc,infra,audit}`. `ENTRYPOINT` немає, маніфест обирає сервер через `command`.

```sh
docker build -t mcp-servers:dev apps/mcp-servers
apps/mcp-servers/smoke_test.sh mcp-servers:dev
```

Smoke-тест для кожної програми перевіряє користувача не root, відмову старту без `MCP_OIDC_*` і `401` без токена. У CI його запускає `image.yml`.

## Local chart

`chart/` installs `mcp-search` and `mcp-calc` in `local` only. They accept access tokens of the Keycloak client `chat` and read the signing keys inside the cluster. After a code change, update the image tag in `chart/values.yaml` (`scripts/local/chat-images.sh tag mcp-servers`).

## Prod values

`chart/values-prod.yaml` runs `search`, `calc`, `graph` and `infra` from an image pinned by digest; `actions` is left out because it has only imitations. `search` and `calc` accept tokens of the client `chat`, `graph` and `infra` of `agent-api`. Embedding and reranker models and addresses are invented values, and traffic to them stays closed until `egress.cidrs` is set.

- `ExternalSecret` `search` reads `mcp/search` (`qdrant-api-key`, the read-only key), `graph` reads `neo4j/neo4j-auth`.
- In prod the chart also opens the API server to `mcp-infra` and the database to the collector and its Job.
- `mcp-infra` has its own ServiceAccount, bound to the ClusterRole `agent-read`, and a one-hour token. Its configuration names the environment `prod` with the Kubernetes API only.
- With `audit.enabled` the chart adds the collector `mcp-audit`, the database `audit-db` in `postgres` and the Job `mcp-audit-migrate`. The operator creates `audit_writer`, `audit_archiver` and the logins `audit_collector` and `audit_archive`; the Job runs as the owner `audit_owner`. Their passwords are read from `postgres/audit-db`, `postgres/audit-db-writer` and `postgres/audit-db-archiver` (`username` as the role, `password`). The collector admits no traffic; `relaySubject` is an invented value.
