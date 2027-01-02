# External Secrets і Reloader

Переносить секрети з OpenBao в `Secret` Kubernetes і перезапускає поди після зміни (003, T008).

Чарти `external-secrets` 3.0.0 і `stakater/reloader` 2.2.21 (Reloader v1.4.25), образи за digest, по одній репліці. Реліз і простір імен: `external-secrets`. External Secrets 3.0 підтримує Kubernetes 1.37.

## Залежить від

- API-сервера Kubernetes і DNS кластера.
- Простору `postgres`: він має існувати до встановлення.
- OpenBao (003/T006): `SecretStore` тут не описаний. Мережа припускає простір `openbao`, мітку `app.kubernetes.io/name: openbao` і порт 8200.
- Argo CD: `clusters/<profile>/apps/external-secrets.yaml`; `prod` adds `values-prod.yaml`. The CRDs are large, so it needs `ServerSideApply=true`.

## Секрет за 5 хвилин

External Secrets перечитує OpenBao за `refreshInterval`, Reloader перезапускає `Deployment`, `StatefulSet` і `DaemonSet`, які посилаються на `Secret`. Решта часу йде на перезапуск подів.

`ValidatingAdmissionPolicy` відхиляє `ExternalSecret` з `refreshInterval`, не вказаним, нульовим або довшим за 2 хвилини, і з іншим `refreshPolicy`, ніж `Periodic`. Політика діє на весь кластер, а не лише на `postgres`.

```yaml
apiVersion: external-secrets.io/v1
kind: ExternalSecret
metadata:
  name: example
  namespace: postgres
spec:
  refreshInterval: 1m
  secretStoreRef:
    kind: SecretStore
    name: openbao
  target:
    name: example
  data:
    - secretKey: password
      remoteRef:
        key: postgres/example
        property: password
```

- Анотація не потрібна: Reloader стежить за всіма навантаженнями своїх просторів. Вимкнути для одного: `reloader.stakater.com/auto: "false"`.
- Оператор CloudNativePG у `postgres` є `Deployment`, тому зміна `Secret`, на який він посилається, перезапустить і його.
- Поди CloudNativePG Reloader не перезапускає: це не `Deployment` і не `StatefulSet`.
- Зміна, зроблена, поки Reloader не працював, може не спричинити перезапуск.

## Встановлення

CRD мають `helm.sh/resource-policy: keep`, тому видалення релізу не видаляє `ExternalSecret` і створені ними `Secret`.

## Права

- Жодних `ClusterRole`: секрети кластера повністю не читаються.
- External Secrets читає й пише `Secret` лише в `postgres` і видає токен лише для `external-secrets-openbao`.
- Reloader читає секрети й оновлює навантаження в `postgres` і `external-secrets`, без прав на Jobs.

A controller watches one namespace only. `ClusterSecretStore`, `ClusterExternalSecret` and `PushSecret` are off.

## Prod consumers

`values-prod.yaml` turns on one more instance of the dependency for each consumer namespace (aliases `eso-<namespace>` in `Chart.yaml`, without CRDs), so no controller can read the Secrets of another namespace, and `openbao` and `ingress` are watched by none. It also:

- creates the namespaces that no earlier sync wave creates, protected from pruning;
- gives each namespace the ServiceAccount `external-secrets-openbao`, whose token only its own controller may request;
- adds the namespaces with long-running consumers to Reloader, which may then read their Secrets and update their workloads;
- adds `NetworkPolicy` `external-secrets-instances` for the pods labelled `ai-platform/component: external-secrets`.

The `SecretStore`s and roles are in [openbao](../openbao/README.md). A new consumer needs an alias, an `eso-<namespace>` entry in both values files and the namespace in `createNamespaces`.

Чарт Reloader не дає задати `enableServiceLinks: false`.

Вебхук і cert-controller вимкнені, тому перевірки `SecretStore` і `ExternalSecret` під час створення, крім схеми CRD і політики оновлення, немає: помилку видно лише в статусі ресурсу.

## Вразливості

Перевірено 2026-12-29: [GHSA-3hf5-r8qv-76j8](https://github.com/external-secrets/external-secrets/security/advisories/GHSA-3hf5-r8qv-76j8) і [GHSA-wqhx-484h-p4r2](https://github.com/external-secrets/external-secrets/security/advisories/GHSA-wqhx-484h-p4r2) та раніші advisory External Secrets виправлені у 3.0.0 або раніше. У [Reloader](https://github.com/stakater/Reloader/security/advisories) advisory не опубліковано. Образи на вразливості не сканувалися.

## Перевірка

Без кластера (потрібен доступ до репозиторіїв чартів): `mise exec -- tests/gitops/external_secrets_test.sh`.

Встановлення, доставку секрету з OpenBao, перезапуск, час доставки, мережеві напрямки й межі ресурсів на живому кластері не перевірено.
