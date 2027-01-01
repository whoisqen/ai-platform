# Типові помилки локального запуску

Команди виконуються з кореня репозиторію. Заголовки нижче містять частину повідомлення, яке друкує скрипт.

## Спочатку

```bash
make doctor
```

`make doctor` перевіряє інструменти, Docker, вільну пам'ять і диск та називає кожну проблему рядком `FAIL:`. `make local` запускає цю перевірку сам.

Профіль задає `PROFILE` (`local`, `local-lite`, `ci`). Команди видалення запускаються з тим самим `PROFILE`, що й створення:

```bash
make local-down PROFILE=ci
```

Кластери `local` і `local-lite` називаються `ai-platform-local`, кластер `ci` називається `ai-platform-ci`. Стан і ключі лежать у `.local/<назва кластера>/`.

Повторний `make local` продовжує перерваний запуск і не перестворює вузли, якщо вони всі є.

A cluster created before the ingress gateway appeared has to be recreated, because the port and the registry mirror are set only when the nodes are created (caches are kept):

```bash
make local-down
make local
```

## Gateway, local Git and registry

- `local` and `local-lite` publish the gateway port on `127.0.0.1:8443`, and pods resolve `*.localhost` through CoreDNS. The `ci` profile gets the Gateway API CRDs and controller: no port, no listener on the node network and no DNS rule.
- `make local` installs Argo CD and applies `clusters/local/root.yaml`; the gateway and certificates are then deployed by Argo CD from [platform/network/ingress](../../platform/network/ingress/README.md).
- The Git repository has a fixed address in the cluster network, and Argo CD only reads from it. `make local` pushes the current commit there as the `main` branch; uncommitted changes are not deployed.
- The image registry is also outside the cluster: nodes read it at `scripts/local/registry.sh address`, and the computer pushes to it at `scripts/local/registry.sh push-address`.
- Backups go to SeaweedFS, also outside the cluster: pods reach it at `scripts/local/s3.sh address`, the computer at `scripts/local/s3.sh endpoint`, bucket `backups`. `make local-down` keeps its volume and keys, `make local-purge` removes them. Retention follows `infra/modules/storage/retention.tf`; an expiry pass runs every hour (`AIP_S3_EXPIRY_INTERVAL`, seconds, read when the container is created).
- The `ci` profile starts none of the local Git, registry and S3.

## Demo

```bash
make demo
```

The target runs `make local`, then `scripts/local/demo.sh`. The script first shows chat, permissions and masking with the `search`, `calc` and `audit` relay programs started on this computer, with a throwaway token issuer, a stand-in for the search index and the demo documents. No model answers in this part: it prints the tool calls of each assistant. It does not test the chat, Keycloak, Qdrant or the indexer, which are not connected to each other in the cluster yet. Without a cluster: `scripts/local/demo.sh offline` (needs Go, Python and openssl), checked by `make test-demo-chat`.

Then it runs `tests/e2e/demo_test.sh`: applications are `Synced` and `Healthy`, a manual change is reverted, `local-simulator` and `local-chat` answer over HTTPS through the gateway, simulator replicas go 1→N→1 under load, and the `model.waiting` alert fires and closes. To check again without starting a cluster: `make test-demo`.

When port 8443 is busy and free memory is below the `make doctor` threshold:

```bash
AIP_GATEWAY_PORT=18443 AIP_MIN_MEMORY_GB=8 make demo
```

Delete the cluster with `make local-down` (image caches are kept), or together with the caches with `make local-purge`.

## Initial passwords

`make local` waits for OpenBao, generates the passwords under `secret/local/` and lists the test accounts. A password is printed only on request: `mise exec -- scripts/local/bootstrap-secrets.sh password <user>`.

### `OpenBao is not ready after`

Check the `openbao` application and pod (`kubectl -n openbao get pods`), then run `make local` again. `AIP_SECRETS_TIMEOUT` sets the wait in seconds.

### `cannot log in to OpenBao`

The store was initialized before the role `local-accounts` existed. Recreate its storage as [platform/security/openbao](../../platform/security/openbao/README.md) describes, or recreate the cluster.

### `port-forward to Keycloak stopped` or `tofu apply failed`

`make local` applies the realm only when Keycloak is installed. Check `kubectl -n keycloak get pods`, then run `make local` again. Port `8080` is changed with `AIP_KEYCLOAK_PORT`.

## Інструменти

### `is not installed`

Встановити названу програму. Docker, make і mise ставляться вручну, решту інструментів ставить mise:

```bash
mise install
```

Якщо mise відмовляється читати `mise.toml` як недовірений, переглянути файл і виконати `mise trust`.

### `mise.toml needs`

Версія інструмента не та, що в `mise.toml`. Виконати `mise install` і запускати через `make`, який сам викликає `mise exec`.

## Ресурси

### `Docker daemon does not answer` або `Docker is not running`

Запустити Docker і перевірити, що `docker info` працює без `sudo`.

### `not enough memory`

Закрити важкі програми й перевірити `free -h`. Поріг враховує запас для наступних етапів; виміри є в [local-resources.md](../local-resources.md). Поріг можна змінити на свій ризик:

```bash
AIP_MIN_MEMORY_GB=8 make local
```

### `not enough disk`

Перевірити диск із даними Docker:

```bash
docker info --format '{{.DockerRootDir}}'
docker system df
```

Кеші цього проєкту видаляє `make local-purge` (разом із кластером `local`; наступний запуск знову все завантажить). Чужі образи, контейнери й томи не видаляти навмання. Поріг змінює `AIP_MIN_DISK_GB`.

Якщо місце закінчилося вже під час завантаження образів, звільнити диск і повторити `make local`.

## Мережа

### `no DNS server answers`

Вузли не отримують відповіді від DNS-серверів комп'ютера. Задати робочі адреси:

```bash
AIP_DNS="<адреса> <адреса>" make local
```

### `cannot create network`

Підмережу `10.5.0.0/24` уже займає інша мережа Docker. Найчастіше це кластер іншого профілю, бо всі профілі беруть одну підмережу. Видалити його своїм профілем:

```bash
make local-down PROFILE=ci
make local-down
```

Після перерваного `make test-cluster` лишається кластер `ai-platform-test`:

```bash
AIP_CLUSTER=ai-platform-test make local-down
```

Мережу, яка не належить проєкту, не видаляти без згоди її власника (`docker network ls`).

### `has no gateway port`

The nodes were created without the gateway port. Recreate the cluster:

```bash
make local-down
make local
```

### `is busy, free it or set AIP_GATEWAY_PORT`

Port `127.0.0.1:8443` is taken by another program (`ss -ltnp`). Free it or, if the program must not be stopped, set another host port:

```bash
AIP_GATEWAY_PORT=18443 make local
```

`*.localhost:8443` addresses then do not work from the computer: the address for the browser and for pods no longer matches, so this is for checks only. A request to the gateway with the right name and Host:

```bash
curl --cacert .local/local-ca.crt --connect-to keycloak.localhost:8443:127.0.0.1:18443 https://keycloak.localhost:8443/
```

### `exists with other settings`

Мережа з назвою кластера вже є, але з іншою підмережею або міткою. Перевірити її:

```bash
docker network inspect ai-platform-local
```

Якщо вона належить проєкту, видалити її разом із кластером тим самим `PROFILE` і повторити `make local`:

```bash
make local-down
make local
```

### `is unreachable`

Репозиторій чарта недоступний. Уже завантажений чарт лежить у `.local/cache/`, тому повторний запуск із ним працює. Для першого запуску потрібна мережа.

Кеші реєстрів мають лише те, що вже завантажувалось. Тому перший запуск потребує доступу до docker.io, ghcr.io, quay.io і registry.k8s.io.

## Створення кластера

### `talosctl cluster create failed`

Скрипт друкує кінець журналу. Повний журнал:

```bash
less .local/ai-platform-local/create.log
docker ps -a --filter label=talos.cluster.name=ai-platform-local
```

`make local-down` видаляє цей журнал разом із кластером, тому спершу прочитати його.

### `Kubernetes API is not ready after 15 minutes` або `not all nodes registered`

Перевірити вузли та їхні журнали, потім повторити `make local`:

```bash
docker ps -a --filter label=talos.cluster.name=ai-platform-local
docker logs --tail 50 ai-platform-local-controlplane-1
```

Якщо повторний запуск падає так само, створити кластер заново (кеші зберігаються):

```bash
make local-down
make local
```

Стан подів, коли API вже відповідає:

```bash
KUBECONFIG=.local/ai-platform-local/kubeconfig mise exec -- kubectl get pods -A
```

## Видалення

### `cannot remove network`

До мережі кластера під'єднано сторонній контейнер. Знайти його, від'єднати й повторити `make local-down`:

```bash
docker network inspect ai-platform-local
```

### `a cache volume is still in use`

Том кешу ще тримає контейнер. Так буває, коли `make local-purge PROFILE=ci` запущено під час роботи кластера `local`: кеші реєстрів мають лише `local` і `local-lite`, а томи спільні. Спершу видалити кластер `local`, потім повторити очищення:

```bash
make local-down
make local-purge
```
