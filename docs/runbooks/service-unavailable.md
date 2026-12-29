# Сервіс недоступний

Алерт `service.up`: сервіс із мітки `service` понад 10 хвилин не має доступних реплік, первинного екземпляра бази або жодної живої цілі збору метрик. Правило: [platform.yaml](../../observability/alerts/platform.yaml).

## Чого ще немає

`make local` ставить лише Cilium і local-path. Prometheus, kube-state-metrics і Alertmanager не розгорнуті, тому алерт поки нікому не надходить. Argo CD, KEDA й оператор PostgreSQL описані чартами, але не встановлюються. Команди нижче на кластері з цими сервісами не перевірялися.

## Коли реагувати

У робочий час одразу, уночі збій чекає до ранку. Маршрути описані в [Alertmanager](../../platform/monitoring/alertmanager/README.md), але він ще не розгорнутий.

## Доступ у local

З кореня репозиторію. Значення `NS` і `SERVICE` взяти з міток алерту `namespace` і `service`.

```bash
export KUBECONFIG="$PWD/.local/ai-platform-local/kubeconfig"
NS=<namespace>
SERVICE=<service>
mise exec -- kubectl get nodes
mise exec -- kubectl -n "$NS" get deployments,statefulsets,poddisruptionbudgets,pods -o wide
mise exec -- kubectl -n "$NS" get events --sort-by=.lastTimestamp
```

Мітка `service` є назвою Deployment, StatefulSet, бази (`Cluster` CloudNativePG) або завдання збору метрик (`job`). За списком визначити, що це.

## Deployment або StatefulSet

Для StatefulSet замість `deployment/` писати `statefulset/`.

```bash
mise exec -- kubectl -n "$NS" describe deployment/"$SERVICE"
mise exec -- kubectl -n "$NS" logs deployment/"$SERVICE" --tail=100
```

- `Pending`: бракує вузла, ресурсів або тому.
- `ImagePullBackOff`: образу немає або пакет приватний ([packages.md](packages.md)).
- `CrashLoopBackOff`: дивитися журнал попереднього запуску.
- Подів немає зовсім: у подіях простору чи ReplicaSet є `FailedCreate`, або Argo CD не синхронізує реліз. Однією з причин є [політика образів](../../policies/images/) (`Deny`). Kyverno у `platform/` ще немає.

Назву пода взяти зі списку вище:

```bash
POD=<под>
mise exec -- kubectl -n "$NS" describe pod/"$POD"
mise exec -- kubectl -n "$NS" logs pod/"$POD" --previous --tail=100
mise exec -- kubectl -n "$NS" describe replicasets
```

Якщо сервер моделі не стартує через ваги:

```bash
mise exec -- kubectl -n "$NS" logs deployment/"$SERVICE" -c check-weights
```

Якщо причина тимчасова, перезапустити:

```bash
mise exec -- kubectl -n "$NS" rollout restart deployment/"$SERVICE"
mise exec -- kubectl -n "$NS" rollout status deployment/"$SERVICE" --timeout=10m
```

## База PostgreSQL

Лише коли оператор встановлений. Бази лежать у просторі `postgres`.

```bash
mise exec -- kubectl -n postgres get clusters.postgresql.cnpg.io
mise exec -- kubectl -n postgres describe clusters.postgresql.cnpg.io/"$SERVICE"
mise exec -- kubectl -n postgres get pods,persistentvolumeclaims -l cnpg.io/cluster="$SERVICE"
mise exec -- kubectl -n postgres logs -l app.kubernetes.io/name=cloudnative-pg --tail=100
```

`Cluster` і PVC не видаляти: разом із ними зникають дані.

## Поди готові, а алерт лишається

Тоді не відповідає ціль збору метрик (`up == 0`). Перевірити порт метрик і мережеві правила сервісу: `mise exec -- kubectl -n "$NS" get networkpolicies`.

## Після зміни релізу

Якщо збій почався після зміни в Git, повернути її комітом `git revert` через pull request. Коли Argo CD встановлений, стан синхронізації видно так: `mise exec -- kubectl -n argocd get applications`.

Ручна зміна в кластері дозволена лише під час аварії та переноситься в Git протягом доби. Argo CD із `selfHeal` може її скасувати.

## OpenBao

OpenBao ще не розгорнутий. Під час відновлення з копії потрібен ключ розпечатування: у prod де він лежить, описано в рядку R6 [secrets.md](../secrets.md). Без ключа копія марна.

## Закриття

Алерт закривається через 5 хвилин після відновлення. Перевірити, що репліки готові, і записати причину в задачі. Не копіювати туди журнали з текстами запитів і документів.
