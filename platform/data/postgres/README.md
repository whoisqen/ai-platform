# Оператор PostgreSQL

[CloudNativePG](https://cloudnative-pg.io) керує базами PostgreSQL (003, T003). Самі бази (`Cluster`) описують сервіси, яким вони потрібні (003/T013).

Чарт `cnpg/cloudnative-pg` 0.30.0, оператор 1.31.0 за digest, одна репліка. CloudNativePG 1.31 підтримує Kubernetes 1.35–1.37; `local` ставить 1.37. Реліз і простір імен: `postgres`.

## Залежить від

- API-сервера Kubernetes і DNS кластера.
- Argo CD: `clusters/<профіль>/apps/postgres.yaml` ще не додано.

## Бази

- Оператор стежить лише за простором `postgres`: `Cluster` і його Secret мають бути тут. Застосунок з іншого простору отримує пароль через OpenBao та External Secrets.
- Паролів у Git немає. Паролі баз за `docs/secrets.md` (S1) генерує 003/T009 в OpenBao; External Secrets створює `Secret` типу `kubernetes.io/basic-auth` у просторі `postgres`, і `Cluster` посилається на нього в `bootstrap.initdb.secret`. Без цього посилання оператор згенерує пароль сам, і його не буде в OpenBao.
- Сертифікати вебхука створює оператор у кластері.
- Типовий образ: `postgresql:19.0-standard-trixie` за digest. Вбудований в оператор варіант `system` застарілий і відрізняється від `standard` лише бінарними файлами Barman Cloud, які для логічних копій (004) не потрібні. Сумісність застосунку з PostgreSQL 19 перевіряє той, хто створює `Cluster`; інший образ задають у `imageName` також за digest.
- `Pooler` без власного образу за digest політика образів відхилить.
- Мережеві політики подів баз тут не описані: їх додає сервіс разом із `Cluster`. Потрібні вхід на 8000 і 5432 від оператора, 5432 від клієнтів, вихід на 6443 і DNS.

## Встановлення

CRD `clusters` і `poolers` більші за межу анотації клієнтського `kubectl apply`: застосовувати `helm install` або `kubectl apply --server-side`, в Argo CD з `ServerSideApply=true`. CRD мають `helm.sh/resource-policy: keep`, тому видалення релізу не видаляє бази.

## Права

- На весь кластер: читання `nodes` і `clusterimagecatalogs`, `get` і `patch` усіх `validatingwebhookconfigurations` та `mutatingwebhookconfigurations`. Останнє чарт не обмежує за назвою.
- У просторі `postgres`: секрети, поди, `pods/exec`, Jobs, `Role` і `RoleBinding`. Хто може створювати `Cluster`, той керує подами цього простору.
- Чарт також створює незв'язані `ClusterRole` для перегляду та зміни ресурсів CloudNativePG.

## Обмеження

- Чарт не дає задати `enableServiceLinks: false`.
- Метрики оператора на порту 8080 без TLS і автентифікації; доступ обмежує політика.

## Вразливості

Перевірено 2026-12-28: усі опубліковані advisory [CloudNativePG](https://github.com/cloudnative-pg/cloudnative-pg/security/advisories) виправлені у 1.31.0 або раніше, зокрема GHSA-725c-v6f3-3fwv. Для PostgreSQL 19 на [postgresql.org](https://www.postgresql.org/support/security/19/) записів немає. Образи на вразливості не сканувалися.

## Мережа

Дозволено лише напрямки з `network-policy.yaml`. Порти 9443 і 6443 не обмежують адресу.

## Перевірка

Без кластера (потрібен доступ до репозиторію чарта): `mise exec -- tests/gitops/postgres_test.sh`.

Встановлення, вебхуки, мережеві напрямки й межі ресурсів на живому кластері не перевірено.

## Logical backups (004, T020)

`backup.yaml` is one `pg_dump --format=custom` CronJob, rendered by `templates/backup.yaml` three times per database in `backup.databases`. There is no write-ahead log archive. `values-prod.yaml` lists the Keycloak database (`keycloak-db`), the only `Cluster` so far, so the CronJobs are rendered for `prod` only. Other profiles render nothing. Its dump runs from the same PostgreSQL 18.7 image as the server (`image` of the entry), because output of a newer `pg_dump` is not guaranteed to restore into an older major version.

| CronJob | Schedule (UTC) | Object key |
| --- | --- | --- |
| `<name>-backup` | every 6 hours | `6h/postgres/<name>/<time>-<pod>.dump` |
| `<name>-backup-daily` | 01:30 | `daily/postgres/<name>/...` |
| `<name>-backup-weekly` | Sunday 02:30 | `weekly/postgres/<name>/...` |

The names follow the alert `backup.job_last_success`. Each dump has a `.sha256` file next to it. A failed dump stops the pod before the upload.

A database is added like this; the basic-auth `Secret` is the one the `Cluster` uses:

```yaml
backup:
  databases:
    - {name: keycloak, database: keycloak, secretName: keycloak-app}
  s3:
    cidrs: [192.0.2.10/32]  # address of the storage
    port: 443
```

Needed outside this chart:

- `Secret` `backup-s3` in namespace `postgres` with `endpoint`, `bucket`, `access-key-id`, `secret-access-key` (S11 in [secrets.md](../../../docs/secrets.md)). The key must be able to write and not delete; lifecycle rules for the three prefixes are 004/T022.
- The network policy of the database must allow 5432 from pods labelled `app.kubernetes.io/name: postgres-backup`; `keycloak-db` does.
- The storage address: `backup.s3.fqdn` (a `CiliumNetworkPolicy`) or `backup.s3.cidrs`. `values-prod.yaml` holds the placeholder name `storage.example.invalid`; the real one comes from the private configuration repository.
- `Secret` `keycloak-db-backup` in namespace `postgres`: the login of the role `keycloak_backup`, which the `Cluster` of `platform/security/keycloak` declares with `pg_read_all_data` only. It is never the owner `Secret` `keycloak-db`. In prod External Secrets fills it and `backup-s3` from OpenBao ([backup chart](../backup/README.md)).
- Roles and other global objects are not dumped: the `Cluster` recreates them from Git.

The rendered scripts were run once in local containers with the pod's user, a read-only root and no capabilities: PostgreSQL 19 dump (trust authentication, no TLS), upload with rclone to `rclone serve s3`, `pg_restore`. Not verified: a cluster, the real storage and its permissions, network policies, the S3 region (none is set), resource limits and `scratchSize`.

Check: `mise exec -- python3 -B tests/gitops/postgres_backup_test.py` (needs PyYAML from `scripts/ci/requirements.txt`, helm and kyverno).
