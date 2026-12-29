# Застосування та перевірка стану `prod`

`infra-apply` запускається вручну з `main`, окремо для `cluster` і `services` (спершу `cluster`). `infra-drift` щодня порівнює обидва стани з кодом. Нічого з цього не запускалося на справжніх GitHub і Nebius.

## Налаштування

Виконує людина один раз у Settings репозиторію. Середовище треба створити до першого запуску: відсутнє GitHub створює сам і без захисту.

| Середовище | Гілки | Рецензенти | Хто користується |
| --- | --- | --- | --- |
| `prod-plan` | лише `main` | немає | job `plan` і `infra-drift` |
| `prod` | лише `main` | обов'язкові | job `apply` |

Секрети задаються **на рівні environment**, не репозиторію, з тими самими назвами в обох середовищах.

| Секрет | Що в ньому |
| --- | --- |
| `CONFIG_REPO` | `<власник>/<приватний репозиторій конфігурації>` |
| `CONFIG_REPO_TOKEN` | читання вмісту й запис issue лише в ньому |
| `TF_ENCRYPTION` | як в [infra/envs](../../infra/envs/README.md), разом із `remote_state_data_sources` |
| `STATE_ACCESS_KEY_ID`, `STATE_SECRET_ACCESS_KEY` | S3-ключ стану |
| `NEBIUS_IAM_TOKEN` | доступ до API Nebius, див. обмеження нижче |
| `SYSTEM_USER_DATA`, `VPN_USER_DATA` | user data серверів |
| `STATE_REPLICATION_SECRETS` | необов'язковий, ключі копіювання стану |
| `PLAN_BUCKET`, `PLAN_S3_ENDPOINT`, `PLAN_S3_REGION` | бакет планів і збережених після збою станів (`drift` їх не читає) |

Змінна репозиторію (не environment) `INFRA_PIPELINES` зі значенням `true` вмикає щоденний `infra-drift`.

У приватному репозиторії мають лежати `infra/envs/prod/{cluster,services}.tfbackend` і `.tfvars`.

### Окрема identity для `prod-plan`

`prod-plan` не чекає схвалення, тому його облікові дані мають бути окремими й не давати змінювати ресурси: роль Nebius лише на перегляд. S3-ключ має читати стан і писати тільки файли блокування та `plans/`. Такі облікові записи в `infra/modules/iam` ще не описані, а чи можна обмежити ключ префіксом, не перевірено. Врахуйте: `TF_ENCRYPTION` і `SYSTEM_USER_DATA` в `prod-plan` однаково дають читати секрети кластера.

### Автентифікація Nebius не вирішена

`NEBIUS_IAM_TOKEN` тимчасовий. Секрет GitHub із ним прострочиться: `drift` почне падати, а `apply`, що чекав схвалення, може не виконатися. Доки немає облікових даних service account, `INFRA_PIPELINES` не вмикати, а перед `apply` оновлювати токен. Чи читає провайдер цю змінну без параметрів у `provider "nebius"`, не перевірено.

## Перегляд плану перед схваленням

Публічний журнал показує лише `changes: yes|no`, ключ плану та `sha256`. Без цих кроків `prod` не схвалювати.

1. Переключитися на той самий коміт, що й у запуску (`git checkout <sha>`).
2. Завантажити план і звірити хеш із журналом job `plan`:

   ```bash
   umask 077
   aws --endpoint-url <endpoint> s3 cp s3://<бакет>/plans/<стан>/<запуск>-<спроба>.tfplan .local/review.tfplan
   sha256sum .local/review.tfplan
   ```

3. Задати `TF_ENCRYPTION` і ключі стану, потім:

   ```bash
   tofu -chdir=infra/envs/prod/<стан> init -lockfile=readonly -backend-config=<конфігурація>/<стан>.tfbackend
   tofu -chdir=infra/envs/prod/<стан> show "$PWD/.local/review.tfplan"
   ```

4. Видалити `.local/review.tfplan`. Вивід `tofu show` чутливий: не копіювати в issue, pull request чи чат.

Відхилені й покинуті плани лишаються в бакеті: правила строку зберігання для `plans/` ще немає.

## Відновлення після `recovery needed`

`apply` змінив ресурси, але бекенд не прийняв новий стан. Зашифрована копія лежить у `errored/<стан>/` бакета планів, використаний план видалено. **Не запускати `apply`, доки стан не відновлено.**

`tofu state push` не читає зашифрований файл (перевірено на 1.13.13), тому його спершу треба розшифрувати в тимчасовому каталозі. Задати `TF_ENCRYPTION` і ключі стану, з кореня репозиторію:

```bash
umask 077
root="$PWD"; work="$(mktemp -d)"
aws --endpoint-url <endpoint> s3 cp s3://<бакет>/errored/<стан>/<файл>.tfstate "$work/terraform.tfstate"
printf 'terraform {\n  encryption {\n    state {\n      enforced = true\n    }\n  }\n}\n' >"$work/main.tf"
(cd "$work" && tofu init && tofu state pull >plain.tfstate)
tofu -chdir="$root/infra/envs/prod/<стан>" init -backend-config=<конфігурація>/<стан>.tfbackend
tofu -chdir="$root/infra/envs/prod/<стан>" state push "$work/plain.tfstate"
rm -rf "$work"
```

- `plain.tfstate` відкритий і містить секрети: не копіювати й видалити одразу.
- Якщо `push` відмовляє через `serial` чи `lineage`, стан уже хтось змінив. `-force` не використовувати без порівняння обох.
- Якщо лишився блок: `tofu force-unlock <ID>`, переконавшись, що інший запуск не працює.
- Після відновлення запустити `infra-drift` і видалити об'єкт з `errored/`.

`STATE NOT SAVED` означає, що копії немає: звірити ресурси в консолі Nebius зі станом і імпортувати або видалити зайві до наступного `apply`.
