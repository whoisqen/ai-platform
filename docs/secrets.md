# Секрети

Перелік секретів платформи: хто їх створює, де вони лежать і як відновлюються. Принцип I [конституції](../.specify/memory/constitution.md) дозволяє створювати вручну лише кореневі ключі й облікові записи з цього документа.

Репозиторій публічний: тут немає значень, імен людей і місць зберігання. Секретів у Git не має бути ([003](../specs/003-identity-security/spec.md), FR-003).

## Що створюється вручну

Повний перелік для принципу I. Людина створює, отримує або переносить:

- кореневі ключі й облікові записи: R1, R2, R3, R4, R6 (файловий ключ розпечатування);
- облікові записи й ключі сервісів і зовнішніх систем: S7, S9 (секрети сервера NetBird), S11, S13, S17, S19, S22, S26;
- перенесення в OpenBao вже згенерованого значення: S8 (очікується), S23;
- доступи CI та приватної конфігурації: C1, C2, C3, C4;
- in prod, every value listed in [OpenBao paths](#openbao-paths) is entered into OpenBao by a person (S1, S2, S3, S11 to S16, S22, S24, S25, S26);
- the Agent Router seeds S27, created as `Secret`s before the first sync.

Рядки R7, S5, S6, S10, S14, S18, S20 можуть потребувати ручного кроку, але спосіб створення не визначений. R5, D1, D2 генерують команди, які запускає людина. Рядки зі станом «Очікується» є непідтвердженими: задача має або підтвердити ручне створення, або автоматизувати його.

## Як читати

- Стан: **код** означає, що секрет уже використовує код репозиторію (на справжньому Nebius нічого з цього не перевірено). **План** означає, що його вимагає задача, ще не виконана. **Очікується** означає, що джерело називає лише сервіс, а секрет випливає з нього й має бути підтверджений задачею.
- Власник усіх секретів — адміністратор платформи (група [`platform-admins`](../specs/003-identity-security/contracts/groups.md)), затверджено людиною 2026-12-29. Це не власники коду з [ownership.md](ownership.md).
- Заміна (затверджено 2026-12-29): паролі й API-ключі кожні 90 днів, ключі шифрування й підпису раз на рік, усе також після інциденту. Порядок заміни там, де його не описано, додає задача сервісу; автоматичної заміни ще немає.
- «Не визначено» означає, що жодне джерело цього не задає.
- «До OpenBao»: секрет потрібен, щоб запустити або відновити OpenBao, тому не може зберігатися лише в ньому.
- Посилання виду `003/T005` означають задачу з `tasks.md` відповідного етапу.

## Кореневі ключі й облікові записи

Вони створюються поза OpenBao. «Сховище кореневих ключів» згадане в [infra/envs](../infra/envs/README.md) і [talos/prod](../talos/prod/README.md), але яке саме це сховище, не визначено. Копія тримається поза хмарою.

| № | Секрет | Власник; хто створює | Де зберігається | Строк і перевипуск | Відновлення | Стан і джерело |
| --- | --- | --- | --- | --- | --- | --- |
| R1 | Пароль шифрування стану й плану OpenTofu (`TF_ENCRYPTION`). До OpenBao | Адміністратор; людина вручну | Сховище кореневих ключів, під час запуску лише змінна середовища | Раз на рік або після інциденту | Лише з копії. Без пароля стан втрачено | Код: [infra/envs](../infra/envs/README.md) |
| R2 | S3-ключ доступу до стану (`AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`). До OpenBao | Адміністратор; людина вручну | Змінні середовища; постійне місце: сховище кореневих ключів (пропозиція) | Кожні 90 днів або після інциденту | Створити новий ключ у Nebius (порядок не описаний). Обліковий запис для нього в коді не описаний | Код: [infra/envs](../infra/envs/README.md) |
| R3 | Ключі доступу облікового запису `state-transfer` (копія стану в інший регіон). Секретну частину передає `TF_VAR_state_replication_secrets` | Адміністратор; обліковий запис створює OpenTofu, ключ людина вручну | Секрет передається write-only і не потрапляє в стан (ID ключів потрапляють). Постійне місце не визначене | Кожні 90 днів або після інциденту. Після заміни збільшити `secrets_version` | Новий ключ, новий `apply` | Код: [infra/envs](../infra/envs/README.md), [replication.tf](../infra/modules/storage/replication.tf) |
| R4 | Доступ адміністратора й CI до API Nebius для `tofu` і `nebius` CLI (провайдер без параметрів у коді). До OpenBao | Адміністратор; людина | Спосіб автентифікації не визначений | Кожні 90 днів або після інциденту | Вхід власним обліковим записом Nebius (не перевірено) | Код: [versions.tf](../infra/envs/prod/cluster/versions.tf) |
| R5 | Ключі кластера Talos (`secrets.yaml`). До OpenBao | Адміністратор; `talos/prod/generate.sh` під час першого запуску | `.local/talos/prod/` поза Git і сховище кореневих ключів | Раз на рік або після інциденту | Лише з копії. Без нього не можна додати вузол | Код: [talos/prod](../talos/prod/README.md), [generate.sh](../talos/prod/generate.sh) |
| R6 | OpenBao unseal key in prod: 32 bytes in a file (`seal "static"`), because OpenBao has no seal for Nebius KMS. Needed before OpenBao | Administrator; a person, by hand | `Secret` `openbao-unseal` (node disks are encrypted) and a copy in the root key store. The key and the OpenBao backup are held by two different people | Once a year or after an incident: [rotation](../platform/security/openbao/README.md). Keep the old key while snapshots made with it exist (14 days) | Create the `Secret` from the copy of the key. Without the key the OpenBao backup is useless | Code: [values-prod.yaml](../platform/security/openbao/values-prod.yaml), 003/T007; not applied to prod |
| R7 | Recovery-ключі й root-токен OpenBao | Не зберігаються: self-init відкликає root-токен; змінами ролей і політик займається вхід `openbao-admin` (токен на 10 хвилин) | Немає | Немає | Немає | 003/T006; перевірено в контейнері, не в кластері |
| R8 | OpenBao credentials for KMS | Not needed: prod does not use KMS (R6) | None | None | None | 003/T007 |
| R9 | TLS certificate and key of OpenBao in prod (`Secret` `openbao-tls`) and the internal CA (`openbao-internal-ca` in `ingress`; `ca.crt` reaches readers as `openbao-ca`). Needed before OpenBao | cert-manager ([certificates](../platform/security/openbao/templates/certificates.yaml)) | Kubernetes `Secret` | Server certificate 1 year, renewed 90 days before the end; restart OpenBao to load it. CA 10 years, renewal keeps the key | cert-manager issues them again; a lost CA means new certificates everywhere | Code: [openbao](../platform/security/openbao/README.md) |

### Похідні від ключів кластера

| № | Секрет | Власник; хто створює | Де зберігається | Строк і перевипуск | Відновлення | Стан і джерело |
| --- | --- | --- | --- | --- | --- | --- |
| D1 | Конфігурація вузлів `controlplane.yaml`, `<пул>.yaml` (містить ключі кластера) | Адміністратор; `generate.sh` | `.local/talos/prod/`; `controlplane.yaml` також у зашифрованому стані й user data сервера | Як у R5 | Згенерувати знову з R5 | Код: [talos/prod](../talos/prod/README.md) |
| D2 | Сертифікати адміністратора: `talosconfig`, `kubeconfig`. До OpenBao | Адміністратор; `generate.sh` і `talosctl kubeconfig` | `.local/talos/prod/` | До закінчення строку дії, не рідше ніж раз на рік | `talosconfig` з R5 через `generate.sh`, `kubeconfig` через `talosctl kubeconfig` | Код: [talos/prod](../talos/prod/README.md). Вхід без Keycloak: 003/T020, T023 |

## Секрети сервісів і зовнішніх систем

За [003](../specs/003-identity-security/spec.md) сервіси отримують секрети з OpenBao через External Secrets: нове значення доходить до сервісу за 5 хвилин. Paths are listed in [OpenBao paths](#openbao-paths). Відновлення всіх значень в OpenBao: копія OpenBao (зберігається 14 днів, [004](../specs/004-observability-backup/spec.md), FR-006, 004/T021) плюс R6.

У колонці «Відновлення» слово «OpenBao» означає саме це.

### Платформа

| № | Секрет | Власник; хто створює | Де зберігається | Строк і перевипуск | Відновлення | Стан і джерело |
| --- | --- | --- | --- | --- | --- | --- |
| S1 | Паролі PostgreSQL | Адміністратор; 003/T009 генерує початкові паролі | OpenBao | Кожні 90 днів або після інциденту | OpenBao | План: 003/T003, T009, T013 |
| S2 | Пароль адміністратора Keycloak і доступ OpenTofu до нього | Адміністратор; 003/T009 (доступ OpenTofu в prod: S23) | OpenBao; стан `services` (очікується, не перевірено) | Кожні 90 днів або після інциденту | OpenBao | Очікується: 003/T013, T014 |
| S3 | Секрети OIDC-клієнтів: Argo CD, Grafana, LibreChat та інших | Адміністратор; `infra/modules/keycloak/` (очікується) | OpenBao; стан `services` (очікується) | Кожні 90 днів або після інциденту | OpenBao або перевипуск у Keycloak | Очікується: 003/T014, T015, 004/T005, 007/T006 |
| S21 | Ключі підпису токенів Keycloak. Витік дозволяє підробити токен будь-якої групи | Адміністратор; Keycloak (очікується) | База Keycloak (очікується, не перевірено) | Раз на рік або після інциденту | З копії PostgreSQL (не перевірено) або нові ключі | Очікується: 003/T013, 004/T020 |
| S22 | `keycloak-admin-client`: секрет тимчасового службового запису `bootstrap` (повні права на сервер Keycloak). До першого `apply` | Адміністратор; людина створює `Secret` у просторі `keycloak` | OpenBao або кореневе сховище до видалення запису | Одноразовий: після `keycloak-bootstrap` видалити запис `bootstrap`, задати `adminClient.id: ""` у значеннях prod і застосувати, і лише тоді видалити `Secret` (інакше под не стартує) | Не потрібне: новий запис створює людина в консолі | Код: [модуль](../infra/modules/keycloak/README.md), 003/T013, T014 |
| S23 | Секрет службового запису `opentofu` для CI (`KEYCLOAK_CLIENT_SECRET`), права лише на realm `platform` | Адміністратор; створює `infra/modules/keycloak-bootstrap/`, переносить людина | OpenBao; середовище CI; локальний зашифрований стан `keycloak-bootstrap` | Кожні 90 днів або після інциденту | Адміністратор перевипускає в консолі `master` | Код: [модуль](../infra/modules/keycloak/README.md), 003/T014 |
| S27 | `ai-gateway-mcp-seed` and `ai-gateway-file-id-seed` in `envoy-gateway-system` (key `seed`, 64 hex characters). Needed before OpenBao: Agent Router is synced in wave 4, OpenBao in wave 9 | Administrator; a person | Kubernetes `Secret` | Once a year or after an incident | New value; what was encrypted with the old one stops working | Code: [agent-router](../platform/network/agent-router/README.md) |
| S4 | Права адміністратора на годину | Адміністратор; `platform/security/admin-access/` | Механізм не визначений | 1 година | Видати знову | План: 003/T024 |
| S5 | TLS-сертифікати вхідного шлюзу та доступ до провайдера публічного DNS | Адміністратор; спосіб видачі не визначений | Не визначено | До закінчення строку дії, не рідше ніж раз на рік | Перевипустити (очікується) | Очікується: 002/T004, [001 research](../specs/001-cluster-foundation/research.md) |
| S6 | Ключ і сертифікати взаємного TLS між autoscaler та адаптером (`tls.crt`, `tls.key`, `ca.crt`) | Адміністратор; хто випускає, не визначено | У prod файли в поді; походження не визначене | До закінчення строку дії, не рідше ніж раз на рік | Випустити знову (спосіб не визначений) | Код приймає файли: [адаптер](../apps/nebius-autoscaler/README.md). План: 006/T018 |
| S7 | Ключ облікового запису `autoscaler` (`--credentials-file`) або тимчасовий `NEBIUS_IAM_TOKEN`. Роль `editor` на проєкт | Адміністратор; обліковий запис створює OpenTofu, ключ людина вручну | Не визначено; очікується OpenBao | Кожні 90 днів або після інциденту; токен тимчасовий | Новий ключ у Nebius | Код: [iam](../infra/envs/prod/cluster/main.tf), [адаптер](../apps/nebius-autoscaler/README.md) |
| S8 | Конфігурація вузла пулу для autoscaler (містить ключі кластера) | Адміністратор; `generate.sh`, у OpenBao переносить людина (очікується) | OpenBao, монтується файлом | Як у R5 | З R5 або OpenBao | План: [контракт](../specs/001-cluster-foundation/contracts/autoscaler.md), п. 3 |
| S9 | NetBird: `store_encryption_key`, a separate `backup_passphrase`, `relay_secret`, `session_cookie_key`, local administrator password, router setup key, device keys | Administrator; a person generates the server secrets by hand, `infra/modules/netbird/rules/` creates the router key | VPN cloud-init (encrypted state) and the root key store. The emergency administrator login must not depend on these keys (FR-007). The cloud-init secrets are needed before OpenBao, so they cannot live only there | Encryption keys once a year, the rest every 90 days, all after an incident; replacing the encryption keys is not described. Router key: one use, 7 days ([replacement](../infra/modules/netbird/README.md)) | A new server from code and the database from the 6-hourly copy; needs the `store_encryption_key` and `backup_passphrase` in use when the copy was made | Code: [netbird](../infra/modules/netbird/README.md), 003/T021; not applied to prod. Device keys: planned, 003/T023 |
| S10 | Ключ CI для входу у VPN під час застосування | Адміністратор; не визначено | GitHub environment (очікується) | Кожні 90 днів або після інциденту | Видати новий | План: 002/T029 |

### Копії, спостереження, асистенти

| № | Секрет | Власник; хто створює | Де зберігається | Строк і перевипуск | Відновлення | Стан і джерело |
| --- | --- | --- | --- | --- | --- | --- |
| S11 | S3-ключ створення копій (без права видалення) і ключ читання для відновлення. Копії NetBird робить сервер VPN. Ключ читання: до OpenBao | Адміністратор; ключ людина вручну (очікується) | Копії: OpenBao; відновлення: сховище кореневих ключів (пропозиція) | Кожні 90 днів або після інциденту | Новий ключ | План: [004](../specs/004-observability-backup/spec.md) FR-008, 004/T019-T023, 003/T021. Облікового запису в коді ще немає |
| S12 | Langfuse: `langfuse-core` (`salt`, `encryption-key` of 64 hex characters, `nextauth-secret`), `langfuse-db` (`username` `langfuse`, `password`), `langfuse-clickhouse` (`password`) and `langfuse-redis` (`default`), both letters and digits only, `langfuse-s3` (bucket read, write, delete, list) and `langfuse-s3-lifecycle` (create the bucket, set lifecycle rules), both `access-key-id` and `secret-access-key`; keys of the access log storage | Administrator; a person | OpenBao | Every 90 days or after an incident; `encryption-key` and `salt` once a year, which may affect stored data | OpenBao | Expected: 004/T009, T010 |
| S13 | Ключ API Datadog (агент, OpenTofu, MCP) | Адміністратор; людина в Datadog | OpenBao; для OpenTofu не визначено | Кожні 90 днів або після інциденту | Новий ключ | Очікується: 004/T008, T015, T027, 007/T034 |
| S14 | Доступ Alertmanager до отримувачів і Jira; сповіщення про витрати | Адміністратор; не визначено | OpenBao | Кожні 90 днів або після інциденту | Новий токен | Очікується: 004/T014, 009/T013 |
| S15 | Паролі MongoDB, Neo4j, ключ Qdrant | Адміністратор; 003/T009 або задача сервісу | OpenBao | Кожні 90 днів або після інциденту | OpenBao | Очікується: 007/T006, T014, T028 |
| S16 | Внутрішні ключі LibreChat (перелік не визначений) | Адміністратор; задача сервісу | OpenBao | Раз на рік або після інциденту; заміна може зачепити збережені дані (не перевірено) | OpenBao | Очікується: 007/T006 |
| S17 | Доступ конекторів до Git, Confluence, Jira, CRM, helpdesk | Адміністратор разом із власником системи; людина в цій системі | OpenBao | Кожні 90 днів або після інциденту | Новий токен у системі | Очікується: 007/T015, T023. У local записані відповіді |
| S18 | OAuth-клієнти систем і токени згоди працівників | Клієнти: адміністратор; токени: видаються за згодою працівника | Клієнти: OpenBao; сховище токенів не визначене | Кожні 90 днів або після інциденту; якщо система задає коротший строк, діє він | Повторна згода | План: 007/T042 |
| S19 | Приватний ключ GitHub App агента | Адміністратор; людина в GitHub | Не визначено; очікується OpenBao | Кожні 90 днів або після інциденту. Виданий ним токен: 1 година, один репозиторій | Новий ключ у GitHub | План: 007/T039 |
| S20 | Ключ кешу відділу (`cache_salt`). Чи є він секретом, не визначено | Адміністратор; не визначено | Якщо секрет: OpenBao, а не `apps/gateway/cache-salt.yaml` | Раз на рік або після інциденту | Нове значення скидає кеш (очікується) | План: 005/T011, T023 |
| S24 | `model-release-github` in `model-tests`: GitHub token of the pre-merge check, this repository only: commit statuses write; contents, pull requests and issues read | Administrator; a person in GitHub | OpenBao, delivered to the `Secret` in `model-tests` | Every 90 days or after an incident | New token in GitHub | Planned: [model release](model-release.md), 008/T028. Not created by code |
| S25 | `model-release-github` in `model-release`: GitHub token of the automatic rollback, this repository only: contents and pull requests write. A separate token, never the one of S24; needs protection of `main` | Administrator; a person in GitHub | OpenBao, delivered to the `Secret` in `model-release` | Every 90 days or after an incident | New token in GitHub | Planned: [model release](model-release.md), 008/T014. Not created by code |
| S26 | `keycloak-db-backup`: login of the read-only PostgreSQL role `keycloak_backup` that dumps the Keycloak database. Reads every table, signing keys included (S21) | Administrator; a person in `prod` | `Secret` in `postgres`; delivered from OpenBao | Every 90 days or after an incident | A new password in the `Secret`; CloudNativePG applies it (expected) | Code: [keycloak](../platform/security/keycloak/README.md), 003/T013. Not run on a cluster |

## OpenBao paths

Every path is under the KV v2 mount `secret/`. The property names are the keys of the Kubernetes `Secret`. An `ExternalSecret` uses the `SecretStore` `openbao` of its own namespace and a `refreshInterval` of 2 minutes or less. A namespace reads `secret/<namespace>/*`; a value used in two namespaces is entered once under `postgres/` and read there by exact path. A person enters the values with the `secrets-writer` role ([OpenBao](../platform/security/openbao/README.md)).

| Namespace | Secret | Path | Properties | Row |
| --- | --- | --- | --- | --- |
| `postgres` | `keycloak-db` | `postgres/keycloak-db` | `username`, `password` | S1 |
| `postgres` | `keycloak-db-backup` | `postgres/keycloak-db-backup` | `username` (`keycloak_backup`), `password` | S26 |
| `postgres` | `langfuse-db` | `postgres/langfuse-db` | `username`, `password` | S12 |
| `postgres` | `backup-s3` | `postgres/backup-s3` | `endpoint`, `bucket`, `access-key-id`, `secret-access-key` | S11 |
| `keycloak` | `keycloak-db` | `postgres/keycloak-db` | `username`, `password` | S1 |
| `keycloak` | `keycloak-admin` | `keycloak/keycloak-admin` | `username`, `password` | S2 |
| `keycloak` | `keycloak-admin-client` | `keycloak/keycloak-admin-client` | `client-secret` | S22 |
| `backup` | `backup-s3` | `postgres/backup-s3` | `endpoint`, `bucket`, `access-key-id`, `secret-access-key` | S11 |
| `backup` | `mongodb-backup` | `backup/mongodb-backup` | `uri` | S15 |
| `monitoring` | `grafana-oidc` | `monitoring/grafana-oidc` | `secret-key`, `client-secret`, `root-url`, `auth-url`, `token-url`, `api-url`, `jwks-url` | S3 |
| `monitoring` | `alertmanager-receivers` | `monitoring/alertmanager-receivers` | `oncall-url`, `jira-user`, `jira-token` | S14 |
| `datadog` | `datadog-api-key` | `datadog/datadog-api-key` | `api-key` | S13 |
| `datadog` | `datadog-cluster-agent-token` | `datadog/datadog-cluster-agent-token` | `token` (32 characters or more) | S13 |
| `argocd` | `argocd-oidc` | `argocd/argocd-oidc` | `clientSecret` | S3 |
| `langfuse` | `langfuse-core` | `langfuse/langfuse-core` | `salt`, `encryption-key`, `nextauth-secret` | S12 |
| `langfuse` | `langfuse-db` | `postgres/langfuse-db` | `username`, `password` | S12 |
| `langfuse` | `langfuse-clickhouse` | `langfuse/langfuse-clickhouse` | `password` | S12 |
| `langfuse` | `langfuse-redis` | `langfuse/langfuse-redis` | `default` | S12 |
| `langfuse` | `langfuse-s3` | `langfuse/langfuse-s3` | `access-key-id`, `secret-access-key` | S12 |
| `langfuse` | `langfuse-s3-lifecycle` | `langfuse/langfuse-s3-lifecycle` | `access-key-id`, `secret-access-key` | S12 |
| `librechat` | `librechat` | `librechat/librechat` | `creds-key`, `creds-iv`, `jwt-secret`, `jwt-refresh-secret`, `session-secret`, `oidc-client-secret`, `mongo-uri`, `gateway-api-key` | S16 |
| `librechat` | `librechat-mongodb` | `librechat/librechat-mongodb` | `username`, `password` | S15 |
| `qdrant` | `qdrant-api-keys` | `qdrant/qdrant-api-keys` | `api-key`, `read-only-api-key` | S15 |
| `neo4j` | `neo4j-auth` | `neo4j/neo4j-auth` | `auth` (`neo4j/<password>`) | S15 |
| `model-tests` | `model-release-github` | `model-tests/model-release-github` | `token` | S24 |
| `model-release` | `model-release-github` | `model-release/model-release-github` | `token` | S25 |
| `night-shift` | `argo-sso` | `night-shift/argo-sso` | `client-id`, `client-secret` | S3 |

## CI та приватна конфігурація

| № | Секрет | Власник; хто створює | Де зберігається | Строк і перевипуск | Відновлення | Стан і джерело |
| --- | --- | --- | --- | --- | --- | --- |
| C1 | R1, R2, R4, S10 і S23 для застосування, перевірки розбіжностей та перевірки копій | Адміністратор; людина | GitHub: захищене середовище (спосіб для запусків за розкладом не визначений) | Кожні 90 днів або після інциденту | Внести з кореневих ключів | План: 002/T029-T030, 004/T023 |
| C2 | Доступ Argo CD до `ai-platform-config` (читання) | Адміністратор; людина | Кластер. До OpenBao, якщо OpenBao розгортає Argo CD (очікується) | Кожні 90 днів або після інциденту | Новий ключ | Очікується: [structure.md](structure.md), [002](../specs/002-gitops-delivery/spec.md) |
| C3 | Доступ CI до `ai-platform-config` (читання значень, створення задач) | Адміністратор; людина | GitHub secrets (очікується) | Кожні 90 днів або після інциденту | Новий токен | План: 002/T030 |
| C4 | Доступ OpenTofu до налаштувань GitHub (захист `main`); токен Renovate | Адміністратор; людина | Не визначено | Кожні 90 днів або після інциденту | Новий токен | Очікується: 002/T018, T025 |

Значення `terraform.tfvars` prod лежать у приватному репозиторії **без секретів**.

## Local і CI

Ці секрети одноразові: відновлення означає створити заново. Вони не переносяться в prod.

| № | Секрет | Хто створює | Де зберігається | Строк | Стан і джерело |
| --- | --- | --- | --- | --- | --- |
| L1 | Ключ розпечатування OpenBao | `scripts/local/keys.sh` | Файл у `.local/` | До видалення `.local/` | Реалізовано: 003/T005; на живому кластері не перевірено |
| L2 | Початкові паролі сервісів і тестових облікових записів; `make local` показує тестові | `scripts/local/bootstrap-secrets.sh` | OpenBao; не в `clusters/local/users.yaml` | Не визначено | План: 003/T001, T009 |
| L3 | Ключ підпису образів розробника; дозволений лише профілю `local` | `make dev`, один раз | `.local/` | До видалення `.local/` | План: 002/T017, T023 |
| L4 | Тимчасовий ключ підпису профілю `ci` | `scripts/ci/image.sh` | Лише запуск CI | Один запуск | План: 002/T015, T023 |
| L5 | SeaweedFS S3 keys (administrator, writer with `s3:PutObject` only, reader) and the gRPC certificate | `scripts/local/s3.sh` | `.local/cache/<cache>/s3/`, outside Git | Until `make local-purge`, which removes them with the data; the next start creates new ones | Code: [s3.sh](../scripts/local/s3.sh), 004/T002 |
| L6 | Локальні Git-сховище та реєстр; паролів немає. Обидва читаються з мережі кластера без автентифікації. Git із мережі лише читається. У реєстр пише окремий контейнер: його порт опубліковано на 127.0.0.1, але писати може й будь-який контейнер із типової мережі Docker `bridge` | Немає секрету | Не зберігається | Не застосовується | 002/T005, T006 |
| L7 | `local-ca`: ключ і сертифікат власного CA шлюзу | cert-manager | Secret у просторі `ingress` | 8760 годин | Код: [platform/network/ingress](../platform/network/ingress/README.md), 002/T004. Довіряти треба лише сертифікату, ключ не виносити |
| L8 | `gateway-tls`: ключ і сертифікат слухача шлюзу | cert-manager | Secret у просторі `ingress` | 2160 годин | Код: [platform/network/ingress](../platform/network/ingress/README.md), 002/T004. Поза `local` створюється поза Git, видавець не визначений |

## Де постійного секрету немає

| Що | Чим замінено | Джерело |
| --- | --- | --- |
| Підпис власних образів | Cosign без постійного ключа, `id-token` GitHub | [001 research](../specs/001-cluster-foundation/research.md), [images-changed.yml](../.github/workflows/images-changed.yml) |
| Публікація в GitHub Packages | `github.token` на час запуску | [image.yml](../.github/workflows/image.yml) |
| Токен працівника | Видає Keycloak, доступ 15 хвилин; сервіс лише перевіряє підпис | [groups.md](../specs/003-identity-security/contracts/groups.md), [auth](../apps/mcp-servers/internal/auth/auth.go) |
| Pull request із форку | Секретів не отримує | [002](../specs/002-gitops-delivery/spec.md), FR-005 |

## Відновлення

Порядок нижче складений за залежностями й **не перевірявся** запуском. Повну інструкцію мають дати 009/T008 і 003/T023.

1. Зібрати те, що потрібне до OpenBao: R1, R2 (або новий), R4, R5, R6, S11 (читання копій), секрети cloud-init VPN із S9, C2.
2. Відновити стан OpenTofu: попередня версія об'єкта в бакеті (90 днів) або копія в іншому регіоні; кроки в [infra/envs](../infra/envs/README.md). Репліка відстає приблизно на 15 хвилин.
3. Відновити вузли з R5 ([talos/prod](../talos/prod/README.md)).
4. Відкрити мережевий доступ до вузлів: VPN або тимчасовий доступ (003/T022).
5. Встановити Cilium і Argo CD, розгорнути OpenBao.
6. Відновити дані OpenBao з копії й розпечатати ключем R6.
7. Переконатися, що сервіси отримують секрети ([009](../specs/009-load-recovery/spec.md), сценарій 2).

Втрата ключа без копії:

- R1: стан не читається. Імпорт наявних ресурсів у новий стан не описаний.
- R5: нові вузли додати не можна. Перестворення кластера не описане.
- R6: копія OpenBao марна, секрети доведеться випустити заново.

## Витік

Секрет із Git, журналу чи іншого відкритого місця вважається викраденим: його треба відкликати й випустити новий. Видалити коміт недостатньо.

- R1 разом із копією стану (або разом із R2, що дає до нього доступ): стан містить конфігурацію Talos і cloud-init VPN, тому замінити треба також R5 і S9.
- Лише R2: стан лишається зашифрованим, але ключ треба відкликати й перевірити цілісність стану.
- R5, D1, D2, S8: порядок заміни ключів кластера не описаний і не перевірений.
- Інші: перевипуск за колонкою таблиці; де вказано «не визначено», порядок має додати задача сервісу разом з інструкцією.

## Не визначено

| Питання | Хто має закрити |
| --- | --- |
| Друга особа з доступом до R6 та копії OpenBao | Людина |
| Сховище кореневих ключів і порядок доступу до нього | Людина |
| Initialization of OpenBao: R7 | 003/T006 |
| Автентифікація `tofu` в Nebius, ключі R2 та C1 | 002/T029 |
| Відновлення OpenBao в тимчасовому кластері щотижневої перевірки без розкриття R6 | 004/T023 |
| Порядок заміни секретів | Задача відповідного сервісу |
| Перевірка сертифікатів D2 та їхні строки | 003/T020, T023 |
