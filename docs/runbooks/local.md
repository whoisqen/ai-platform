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
