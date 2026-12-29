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

Кластер, створений до появи вхідного шлюзу, треба перестворити, бо порт і дзеркало реєстру задаються лише під час створення вузлів (кеші зберігаються):

```bash
make local-down
make local
```

## Шлюз, локальні Git і реєстр

- `local` і `local-lite` публікують порт шлюзу на `127.0.0.1:8443`, а поди знаходять `*.localhost` через CoreDNS. Профіль `ci` отримує CRD і контролер Gateway API: без порту, слухача на мережі вузла й правила DNS.
- `make local` ставить Argo CD і застосовує `clusters/local/root.yaml`; шлюз і сертифікати розгортає вже Argo CD із [platform/network/ingress](../../platform/network/ingress/README.md).
- Git-сховище має сталу адресу в мережі кластера, і з неї Argo CD лише читає. `make local` відправляє туди поточний коміт гілкою `main`; незакомічені зміни не розгортаються.
- Реєстр образів також поза кластером: вузли читають його за адресою `scripts/local/registry.sh address`, а пишуть у нього з комп'ютера за адресою `scripts/local/registry.sh push-address`.
- Профіль `ci` локальних Git і реєстру не запускає.

## Демо

```bash
make demo
```

Ціль виконує `make local`, потім `tests/e2e/demo_test.sh`: застосунки `Synced` і `Healthy`, повернення ручної зміни, HTTPS-відповідь `local-simulator` і `local-chat` через шлюз, репліки симулятора 1→N→1 під навантаженням, алерт `model.waiting` спрацьовує й закривається. Повторно перевірити без запуску кластера: `make test-demo`.

Коли порт 8443 зайнятий і вільної пам'яті менше за поріг `make doctor`:

```bash
AIP_GATEWAY_PORT=18443 AIP_MIN_MEMORY_GB=8 make demo
```

Видалення кластера: `make local-down` (кеші образів лишаються), разом із кешами `make local-purge`.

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

Вузли створені без порту шлюзу. Перестворити кластер:

```bash
make local-down
make local
```

### `is busy, free it or set AIP_GATEWAY_PORT`

Порт `127.0.0.1:8443` зайнятий іншою програмою (`ss -ltnp`). Звільнити його або, якщо програму зупиняти не можна, задати інший порт хоста:

```bash
AIP_GATEWAY_PORT=18443 make local
```

Адреси `*.localhost:8443` тоді з комп'ютера не працюють: адреса для браузера й подів перестає збігатися, тому це лише для перевірок. Запит до шлюзу з правильними назвою та Host:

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
