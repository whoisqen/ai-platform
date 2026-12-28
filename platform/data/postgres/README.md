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
