# KEDA

Масштабує репліки моделей за розкладом і метриками Prometheus, зокрема до нуля (006, T002). Правила `ScaledObject` лежать у `serving/`.

Чарт `kedacore/keda` 2.21.2, образи за digest, по одній репліці. Простір імен: `keda`.

## Залежить від

- API-сервера Kubernetes і DNS кластера.
- Prometheus: джерело метрик і споживач метрик оператора на порту 8080. Політика припускає простір `monitoring`, мітку `app.kubernetes.io/name: prometheus` і порт 9090.
- Argo CD: у `local` це `clusters/local/apps/keda.yaml`.

KEDA 2.21 тестується на Kubernetes 1.34–1.36. Іншу версію кластера треба перевірити.

## Права

- `ClusterRole` не читає секрети й не видає токени; довільні `*/scale` вимкнено. Інші scale-ресурси, крім Deployment і StatefulSet, потребують зміни `rbac`.
- У просторі `keda` оператор читає й пише секрети (власні сертифікати). `TriggerAuthentication` поза `keda` не може посилатися на Secret: потрібен `ClusterTriggerAuthentication`.
- Чарт не дозволяє прибрати: читання configmaps, pods, services у всьому кластері, керування HPA й Jobs, зміну `validatingwebhookconfigurations` і `apiservices`, `system:auth-delegator` для сервера метрик.

## Відкрита вразливість

[GHSA-2888-9c3p-wjq9](https://github.com/kedacore/keda/security/advisories/GHSA-2888-9c3p-wjq9) (medium) у 2.21.2 не виправлена: `CloudEventSource` отримує події з чужих просторів. Не створювати `CloudEventSource` і не давати прав на нього, доки не вийде виправлення.

## Мережа

Дозволено лише напрямки з `network-policy.yaml`. Правила для портів 6443 і 9443 не обмежують адресу.

## Перевірка

Без кластера (потрібен доступ до репозиторію чарта): `mise exec -- tests/gitops/keda_test.sh`.

Наживо в `local` на Kubernetes 1.37 перевірено встановлення й масштабування за чергою з Prometheus (`make demo`). Заборонні напрямки не перевірялись.

Network directions of the scaling services, offline: `make test-scaling-network`. The model server policy is rendered only when `helm` is present; `AIP_LIVE=1 tests/network/scaling_test.sh` also probes a live local cluster. It covers KEDA, Prometheus and the scaled simulator only: the policies of Cluster Autoscaler, Argo Workflows and the night shift form are not checked by it.
