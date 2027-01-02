# Ваги моделей

Чарт запускає одне завдання на модель: завантажує файли в `<claimName>/<name>/<revision>`, звіряє суми й ставить позначку `.verified`. Под моделі стартує лише з цією позначкою (FR-004).

## Запуск

```sh
helm template <назва> serving/weights -f <запис каталогу> \
  --set sourceRepo=<організація>/<назва> --set-file sums=<шлях>/SHA256SUMS
```

`SHA256SUMS` має формат виводу `sha256sum` (`<сума>  <відносний шлях>`), а його сума дорівнює `sha256` запису каталогу. Lists of the prod records are in [`sums/`](sums/), `sourceRepo` is a record field. Завантажуються лише перелічені файли. Шляхи складаються з латинських літер, цифр і `._/-`.

## Prod

| Path | Content |
| --- | --- |
| `claim/` | Chart of the `ReadWriteMany` claim `model-weights`, installed once in the namespace `models` |
| `prod/<model>.yaml` | `sums` of one prod record |

The Job of a record is rendered with `valueFiles: [values.yaml, ../catalog/prod/<model>.yaml, prod/<model>.yaml]`. No Application in `clusters/prod` installs the claim or the Jobs yet.

## Поведінка

| Випадок | Результат |
| --- | --- |
| Усі суми правильні | Записано `.verified` із `sha256` каталогу |
| Сума `SHA256SUMS` або формат хибні | Нічого не завантажено |
| Файл із хибною сумою | Позначки немає, завдання завершується з помилкою |
| Повторний запуск | Файли звіряються знову, правильні не завантажуються |
| Обрив завантаження | Частина лишається в `<файл>.part` і докачується |
| Файл поза списком у каталозі моделі | Позначки немає; файл прибирає людина |

Завершене завдання з тією самою назвою само не перезапускається: для повторної звірки його треба видалити.

## Мережа й доступ

- Завдання працює під UID 65534 без токена ServiceAccount.
- Вхідний трафік заборонено. Вихідний: DNS і 443 до хостів із `egressFQDNs` (`CiliumNetworkPolicy`).
- Токени джерела не підтримуються, тому доступні лише відкриті моделі.

## Залежності й обмеження

- The claim `claimName` (`ReadWriteMany`) comes from [`claim/`](claim/), not from the release of a model.
- Под перевіряє лише позначку, ваги під час старту повторно не хешуються. Зміну файлів після позначки виявляє тільки повторний запуск завдання.
- У кластері завдання не запускалося: права на спільній файловій системі, мережеві правила та завантаження з джерела не перевірені.
- Межі CPU і пам'яті є припущеннями.

## Перевірка

```sh
python3 serving/weights/fetch_test.py
python3 serving/weights/job_test.py
```

Перший тест потребує лише `sh` і `curl`, другий також `helm` і залежності з `serving/catalog/tests/requirements.txt`.
