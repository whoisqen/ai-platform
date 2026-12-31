# Середовища OpenTofu

Тут лежать значення середовищ. Модулі з `../modules/` значень середовища не містять.

## Каталоги

Кожен стан має власний кореневий каталог. Хмарне середовище одне: `prod`.

| Файл | Призначення |
| --- | --- |
| `terraform.tfvars.example` | вигадані значення змінних: локація `region`, тип GPU `gpu_platform` і `gpu_preset` та інше |
| `backend.tfbackend.example` | бакет, ключ, регіон і endpoint стану |

```bash
tofu -chdir=prod/cluster init -backend-config=<шлях>/cluster.tfbackend
tofu -chdir=prod/cluster apply -var-file=<шлях>/cluster.tfvars
```

`gpu_platform` і `gpu_preset` OpenTofu лише передає далі виходами: пули GPU створює autoscaler за своїм `config.yaml`.

Тести без хмари: `./tests/cluster/infra_envs_test.sh`.

## Два стани

Середовище `prod` має два окремі стани (FR-006).

| Стан | Каталог | Що містить | Ключ у бакеті стану |
| --- | --- | --- | --- |
| `cluster` | `<середовище>/cluster/` | мережа, системний пул, сервер VPN, сховища, DNS, облікові записи | `<середовище>/cluster.tfstate` |
| `services` | `<середовище>/services/` | ресурси сервісів для готового кластера | `<середовище>/services.tfstate` |

Окремо від цих двох є одноразовий корінь `prod/keycloak-bootstrap/`: його застосовує людина між розгортанням Keycloak і першим `services`, стан локальний і зашифрований ([кроки](../modules/keycloak/README.md)).

`cluster` застосовується першим. `services` читає лише його виходи й нічого в ньому не змінює. Пули GPU не входять до жодного стану: їх створює Cluster Autoscaler.

Справжні значення prod лежать у приватному репозиторії `ai-platform-config`, а не тут.

## Timed apply

`prod/apply.sh cluster|services` plans one state, asks for `yes`, applies exactly the saved plan and reports the time against the 2 hour limit of SC-007. Run it by hand, not in CI, with `tofu`, `trivy` and `python3` on PATH (`mise exec --`). The terminal output is sensitive: do not copy it to issues or pull requests.

```bash
export CONFIG_DIR=<private config>/infra/envs/prod   # <state>.tfbackend and <state>.tfvars
export TF_ENCRYPTION=...                             # plus the state S3 keys and provider credentials
mise exec -- infra/envs/prod/apply.sh cluster
# manual step: Keycloak bootstrap, see ../modules/keycloak/README.md
export KEYCLOAK_CLIENT_SECRET=...
mise exec -- infra/envs/prod/apply.sh services
```

- First `cluster` run: add `backend_override.tf` as in the first-run steps below (`Перший запуск`); the script then skips the backend config. Migrate the state afterwards and delete the local state files: without the override the script refuses to run while `terraform.tfstate` is there.
- Counted: init, plan and apply of every run that reached apply, failed ones included. Not counted: the wait at the prompt, the Keycloak step and the state migration.
- Times are kept in `.local/infra-apply-times`. Delete it before a new measurement.

Test without cloud: `make test-infra-timed-apply`.

## Шифрування

Стан і план шифрує сам OpenTofu, ще до відправлення в S3. Це потрібно, бо в стан потрапляють конфігурація Talos і cloud-init сервера VPN.

У коді середовища лише вимога шифрувати:

```hcl
terraform {
  encryption {
    state {
      enforced = true
    }
    plan {
      enforced = true
    }
  }
}
```

Постачальник ключа, метод і пароль передаються тільки змінною середовища `TF_ENCRYPTION`:

```hcl
key_provider "pbkdf2" "state" {
  passphrase = "<пароль зі сховища кореневих ключів>"
}
method "aes_gcm" "state" {
  keys = key_provider.pbkdf2.state
}
state {
  method = method.aes_gcm.state
}
plan {
  method = method.aes_gcm.state
}
remote_state_data_sources {
  default {
    method = method.aes_gcm.state
  }
}
```

- Блок `remote_state_data_sources` потрібен каталогу `services`: без нього він не прочитає зашифрований стан `cluster`.
- Без `TF_ENCRYPTION` OpenTofu зупиняється з помилкою `Invalid expression` у блоках `state` і `plan`: перевірено на `plan`; `init -backend=false` і `validate` проходять.
- Пароль не комітиться, не пишеться в `.tfvars` і не друкується в журнал. Втрата пароля означає втрату стану, тому його копія зберігається поза хмарою разом з іншими кореневими ключами.

## Зберігання та блокування

Стан лежить у бакеті Object Storage з версіями, який описує модуль `../modules/storage/`.

```hcl
terraform {
  backend "s3" {
    bucket       = "<бакет стану>"
    key          = "<середовище>/cluster.tfstate"
    region       = "<регіон>"
    endpoints    = { s3 = "https://storage.<регіон>.nebius.cloud" }
    use_lockfile = true

    skip_credentials_validation = true
    skip_region_validation      = true
    skip_requesting_account_id  = true
    skip_metadata_api_check     = true
  }
}
```

- Ключі доступу беруться з `AWS_ACCESS_KEY_ID` і `AWS_SECRET_ACCESS_KEY`. Ключ створюється вручну, а не OpenTofu, щоб секрет не потрапив у стан.
- `use_lockfile = true` блокує стан файлом поруч із ним, другий одночасний запуск отримує помилку.
- `-lock=false` не використовується.

## Версії та копія

- Database copies: retention by prefix is in `../modules/storage/retention.tf`; the group `<name>-backup-writer` may only upload. Its access key is created by hand. Not verified on Nebius: that `storage.uploader` cannot delete and that a bucket policy accepts a group of another project.
- Попередні версії стану зберігаються 90 днів: правило `noncurrent_version_expiration` у модулі storage.
- Для копії стану модуль storage створює бакет `<name>-state-replica` в іншому регіоні ЄС і в окремому проєкті.
- Копіює `nebius_storage_v1_transfer` (`../modules/storage/replication.tf`), доки заданий `state_replication`.

## Копіювання стану

1. Перший `apply` без `state_replication` створює бакети та обліковий запис `<name>-state-transfer` з правами читати основний бакет і писати в репліку.
2. Вручну створити для нього ключ доступу. Джерело й призначення можуть мати той самий ключ.
3. Другий `apply`: ідентифікатори ключів у `state_replication`, секрети лише змінною `TF_VAR_state_replication_secrets`.

- Секретні ключі передаються write-only полями й не записуються в стан і план; ідентифікатори ключів у стані є.
- Після заміни ключа збільшити `secrets_version`, інакше зміна секрету не помітна.
- Копіюється лише поточна версія кожного об'єкта; власні версії репліка накопичує з моменту налаштування.
- Видалення не переносяться, тому в репліці може лишитися `.tflock`: після переходу на копію його треба прибрати (`tofu force-unlock`).
- Інтервал копіювання типовий для Nebius (15 хвилин), стільки стану можна втратити.

## Перший запуск

Бакет стану не може зберігати стан до того, як його створено.

1. Застосувати `cluster` з локальним станом, уже з увімкненим шифруванням.
2. Для цього на перший `apply` покласти в каталог потрібного середовища незакомічений `backend_override.tf` (вміст нижче). Сам `versions.tf` не міняти. Потім видалити файл і виконати `tofu init -migrate-state -backend-config=<файл>`.

   ```hcl
   terraform {
     backend "local" {}
   }
   ```
3. Переконатися, що об'єкт з'явився в бакеті, і видалити локальні файли стану.

## Відновлення

- Зіпсований стан: повернути попередню версію об'єкта в бакеті.
- Втрачений регіон: направити `backend` на копію в іншому регіоні (`-backend-config` з бакетом репліки, `tofu init -reconfigure`).

## Не перевірено

Шифрування й читання зашифрованого стану `cluster` з `services` перевірено локально на `terraform_data` з локальним станом. Без хмарного облікового запису не перевірено: сам `apply` середовищ, права ролей на рівні бакета, копіювання стану, блокування `use_lockfile` в Object Storage Nebius (потрібні умовні записи S3), сумісність контрольних сум S3 з OpenTofu та перенесення локального стану в бакет.
