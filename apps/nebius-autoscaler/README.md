# nebius-autoscaler

Адаптер Cluster Autoscaler для пулів GPU в Nebius. Реалізує протокол `externalgrpc` за [контрактом](../../specs/001-cluster-foundation/contracts/autoscaler.md). Перевірений лише проти імітації API Nebius.

## Запуск

```bash
nebius-autoscaler --config config.yaml --tls-cert tls.crt --tls-key tls.key --tls-client-ca ca.crt \
  --credentials-file sa.json --listen :8086
```

Замість `--credentials-file` можна задати тимчасовий токен у `NEBIUS_IAM_TOKEN`. Без клієнтського сертифіката з'єднання не приймається, мінімальна версія TLS 1.3.

У конфігурації Cluster Autoscaler (`--cloud-config`) треба збільшити `grpc_timeout`: типових 5 секунд не вистачає на три спроби.

```yaml
address: nebius-autoscaler:8086
cert: /tls/tls.crt
key: /tls/tls.key
cacert: /tls/ca.crt
grpc_timeout: 60s
```

## Конфігурація

Приклад із вигаданими значеннями: [internal/provider/testdata/config.yaml](./internal/provider/testdata/config.yaml). Конфігурація вузла пулу читається з `machineConfigFile` під час кожного запуску сервера. Адаптер підставляє `${PROVIDER_ID}` (обов'язково) і `${NODE_NAME}`. Разом із підстановкою файл має вміщуватися в 32768 байтів.

`nebius.securityGroupIDs` обов'язковий: без нього сервер отримав би типову групу мережі, яка дозволяє все. Для вузлів сюди передається вихід `nodes_security_group_id` модуля `infra/modules/network`, а `nebius.subnetID` бере вихід `subnet_id` того самого модуля.

`nebius.filesystems` обов'язковий: це спільні файлові системи, які отримує кожен сервер усіх пулів, у режимі читання й запису. Без диска ваг під із томом `weights` писав би на локальний диск вузла. `id` бере вихід `weights_filesystem_id` стану `infra/envs/prod/cluster`, а `mountTag` має збігатися з `tag` у `talos/prod/all-nodes.yaml` (`weights`). Адаптер перевіряє лише, що список непорожній, `id` заповнені, а `mountTag` не повторюються.

У `template.cpu` і `template.memory` задаються значення, доступні подам (allocatable) після системних резервів, інакше autoscaler додасть сервер під под, який на ньому не поміститься.

## Temporary (preemptible) pools

A pool with `preemptible: true` orders preemptible servers: `on_preemption: STOP`, `recovery_policy: FAIL` and the current spot price. The field is optional and defaults to `false`. Cluster Autoscaler prefers pools named `<pool>-preemptible` ([priorities.yaml](../../platform/gpu/cluster-autoscaler/priorities.yaml)), so give the temporary pool that name.

```yaml
pools:
  - name: gpu-shared
    machineConfigFile: /config/gpu-shared.yaml
    # the other pool fields
  - name: gpu-shared-preemptible
    preemptible: true
    machineConfigFile: /config/gpu-shared.yaml
    # the other pool fields, with the same template.labels
```

Both pools may read the same `machineConfigFile`, so their nodes join with the same labels and run the same workloads. `template.labels` of both pools must match those labels. `${NODE_NAME}` and `${PROVIDER_ID}` still differ per server.

On `Refresh` the adapter deletes a configured preemptible server that is `STOPPED`: it is not started again and its boot disk is not left billed. Autoscaler orders a new server if pods are still pending. This also applies to a preemptible server stopped by hand. A stopped regular server is left as it is.

## Як працює

- Стан відновлюється зі списку серверів за мітками `ai-platform-cluster` і `ai-platform-pool`. Інші сервери адаптер не змінює.
- Сервер створюється зупиненим, бо `providerID` містить його id. Наступний `Refresh` передає конфігурацію й запускає сервер.
- Назва сервера `<кластер>-<пул>-<номер>` з найменшим вільним номером, тому повтор після перезапуску не створює дубліката.
- Назву, зайняту чужим сервером, адаптер пропускає й бере наступний номер (до трьох за один запит).
- Брак місць або квоти стає помилкою екземпляра `OutOfResources`; autoscaler сам прибирає такий екземпляр.
- Вузол, який не приєднався за `provisionTimeout` (15 хвилин), видаляє сам autoscaler: адаптер передає цей час у `NodeGroupGetOptions`. У межах мінімуму пулу autoscaler такий вузол не видаляє.
- `Cleanup` нічого не закриває: з'єднання з Nebius закриваються під час зупинки адаптера.

## Виведення пулу

Сервери пулу, якого немає в `config.yaml`, адаптер не обліковує й не видаляє, лише один раз пише попередження. Тому пул прибирають або перейменовують у такому порядку:

1. Задати `minSize: 0` і перезапустити адаптер. Для перейменування тут же додати пул із новою назвою.
2. Прибрати навантаження зі старого пулу й дочекатися, доки autoscaler видалить усі його сервери.
3. Перевірити в Nebius, що серверів із міткою `ai-platform-pool` старого пулу немає.
4. Прибрати пул із `config.yaml` і перезапустити адаптер.

## Неперевірене на справжньому Nebius

- чи дозволяє `Update` змінити `cloud_init_user_data` і `stopped` у зупиненого сервера та чи зберігає решту полів;
- чи читає Talos конфігурацію з `cloud_init_user_data`;
- чи унікальна назва сервера в межах проєкту;
- чи повертає `X-Idempotency-Key` ту саму операцію для повторного `Create`;
- коли саме приходить брак місць: у відповіді, в операції створення чи під час запуску;
- чи створюється зупинений сервер без резервування GPU;
- назви платформ, пресетів і тип диска `NETWORK_SSD`;
- чи приєднується файлова система до зупиненого сервера, чи лишається після `Update` і чи монтує її Talos через virtiofs.

## Сторонній код

Файли `internal/protos/` скопійовано без змін із [kubernetes/autoscaler](https://github.com/kubernetes/autoscaler), тег `cluster-autoscaler-1.37.0` (`cluster-autoscaler/cloudprovider/externalgrpc/protos`), ліцензія Apache 2.0.

## Перевірка

```bash
go test ./...
```
