# GPU працює без навантаження

Алерт `gpu.idle_at_night`: завантаження картки з міток `gpu` та `instance` 30 хвилин дорівнює 0 у час до 07:00, після 19:00 або у вихідний (Europe/Kyiv). Уночі будить цей алерт і `cost.pool_off_schedule` ([cost.md](cost.md#pool-running-outside-the-schedule)): картка коштує грошей. Правило: [platform.yaml](../../observability/alerts/platform.yaml).

## Чого ще немає

У репозиторії немає GPU-вузлів у local, експортера метрик GPU, KEDA в кластері, правил `ScaledObject` і записів каталогу моделей у профілях. Чарти Prometheus, Alertmanager і GPU Operator є, але не розгорнуті. Тому алерт поки нікому не надходить, а команди нижче на кластері з GPU не перевірялися.

## Чи алерт справжній

- Пул `shared` за [schedule.yaml](../../serving/schedule.yaml) працює завжди. Якщо картка з нього, алерт хибний: картці бракує мітки `pool="shared"` у метриках (relabel, не підтв.). Модель не вимикати, виправити збір метрик.
- Правило не знає свят, а календар свят є в `schedule.yaml`.
- `instance` є адресою джерела метрик і може не збігатися з назвою вузла (не підтв.).

## Хто займає картку

`KUBECONFIG` має вказувати на кластер із GPU. У `local` GPU немає.

```bash
mise exec -- kubectl get nodes
mise exec -- kubectl get pods -A -l app.kubernetes.io/name=model-server -L ai-platform/pool -o wide
mise exec -- kubectl get pods -A -o json | mise exec -- jq -r '.items[] | select(any(.spec.containers[]; .resources.limits["nvidia.com/gpu"])) | [.metadata.namespace, .metadata.name, .spec.nodeName] | @tsv'
mise exec -- kubectl get deployments -A -l app.kubernetes.io/name=model-server
```

## Що працює на вузлі з алерту

Відповідність `instance` вузлу не підтверджена. Відкинути порт і порівняти адресу з адресами вузлів або подів (так знаходиться под експортера та його вузол):

```bash
ADDRESS=<адреса з instance без порту>
mise exec -- kubectl get nodes -o wide
mise exec -- kubectl get pods -A -o wide --field-selector status.podIP="$ADDRESS"
NODE=<вузол>
mise exec -- kubectl get pods -A -o wide --field-selector spec.nodeName="$NODE"
```

Якщо на вузлі немає подів із GPU, модель уже зупинена, а платний вузол лишився: проблема в зменшенні пулу. Autoscaler ще не розгорнутий, порядок ручного видалення вузла не описаний: передати власнику інфраструктури.

## Якщо на вузлі є модель

`NS` і `NAME` взяти з виводу:

```bash
NS=<namespace>
NAME=<deployment>
mise exec -- kubectl -n "$NS" get deployment/"$NAME" -o wide
mise exec -- kubectl -n "$NS" get horizontalpodautoscalers
```

## Дія

1. Переконатися, що нічне навантаження не очікується (наприклад, пакетне завдання, яке ще не почало рахувати).
2. Якщо модель мала зупинитися за розкладом, виправити розклад або `replicas.min` у записі каталогу через pull request. Розклад перевіряє `make test-schedule`.
3. Якщо под із GPU не належить жодній моделі з Git, з'ясувати, хто його створив, перш ніж щось зупиняти.
4. Ручна зупинка репліки дозволена лише під час аварії: `mise exec -- kubectl -n "$NS" scale deployment/"$NAME" --replicas=0`. Це тимчасовий захід, який autoscaler або Argo CD можуть скасувати; зміну перенести в Git протягом доби. Зупинка репліки сама не прибирає платний вузол: перевірити, що кількість вузлів зменшилася.

## Закриття

Алерт закривається, коли картка отримує навантаження, зникає з метрик або настає робочий час. Записати причину в задачі.
