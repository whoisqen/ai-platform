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

У `template.cpu` і `template.memory` задаються значення, доступні подам (allocatable) після системних резервів, інакше autoscaler додасть сервер під под, який на ньому не поміститься.

## Як працює

- Стан відновлюється зі списку серверів за мітками `ai-platform-cluster` і `ai-platform-pool`. Інші сервери адаптер не змінює.
- Сервер створюється зупиненим, бо `providerID` містить його id. Наступний `Refresh` передає конфігурацію й запускає сервер.
- Назва сервера `<кластер>-<пул>-<номер>` з найменшим вільним номером, тому повтор після перезапуску не створює дубліката.
- Брак місць або квоти стає помилкою екземпляра `OutOfResources`; autoscaler сам прибирає такий екземпляр.
- Вузол, який не приєднався за `provisionTimeout` (15 хвилин), видаляє сам autoscaler: адаптер передає цей час у `NodeGroupGetOptions`. У межах мінімуму пулу autoscaler такий вузол не видаляє.
- `Cleanup` нічого не закриває: з'єднання з Nebius закриваються під час зупинки адаптера.

## Неперевірене на справжньому Nebius

- чи дозволяє `Update` змінити `cloud_init_user_data` і `stopped` у зупиненого сервера та чи зберігає решту полів;
- чи читає Talos конфігурацію з `cloud_init_user_data`;
- чи унікальна назва сервера в межах проєкту;
- чи повертає `X-Idempotency-Key` ту саму операцію для повторного `Create`;
- коли саме приходить брак місць: у відповіді, в операції створення чи під час запуску;
- чи створюється зупинений сервер без резервування GPU;
- назви платформ, пресетів і тип диска `NETWORK_SSD`.

## Сторонній код

Файли `internal/protos/` скопійовано без змін із [kubernetes/autoscaler](https://github.com/kubernetes/autoscaler), тег `cluster-autoscaler-1.37.0` (`cluster-autoscaler/cloudprovider/externalgrpc/protos`), ліцензія Apache 2.0.

## Перевірка

```bash
go test ./...
```
