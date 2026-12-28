# demo-data

Образ із вигаданими документами двох відділів для local і `ci`. Реальних людей, клієнтів, цін і правил тут немає; кожен документ має позначку «Синтетичний документ».

Документи лежать у `/demo-data/<відділ>/`: `support` і `sales`. Образ містить busybox, тому документи можна скопіювати в доступний на запис каталог без root:

```sh
docker run --rm --read-only --tmpfs /out:mode=1777 <образ> sh -c 'cp -r /demo-data/. /out/ && find /out -type f'
```

Монтування як том-образ Kubernetes не перевірено.

Типово образ працює від UID 65534 і друкує список файлів. Повний набір документів і питань для перевірки пошуку додає етап 007.

## Перевірка

```sh
docker build -t demo-data:dev images/demo-data
images/demo-data/smoke_test.sh demo-data:dev
```
