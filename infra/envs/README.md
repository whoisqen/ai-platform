# Середовища OpenTofu

Тут лежать значення середовищ. Модулі з `../modules/` значень середовища не містять.

## Два стани

Кожне хмарне середовище (`stage`, `prod`) має два окремі стани (FR-006).

| Стан | Каталог | Що містить | Ключ у бакеті стану |
| --- | --- | --- | --- |
| `cluster` | `<середовище>/cluster/` | мережа, системний пул, сервер VPN, сховища, DNS, облікові записи | `<середовище>/cluster.tfstate` |
| `services` | `<середовище>/services/` | ресурси сервісів для готового кластера | `<середовище>/services.tfstate` |

`cluster` застосовується першим. `services` читає лише його виходи й нічого в ньому не змінює. Пули GPU не входять до жодного стану: їх створює Cluster Autoscaler.

Справжні значення prod лежать у приватному репозиторії `ai-platform-config`, а не тут.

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
- Без `TF_ENCRYPTION` OpenTofu зупиняється ще на `init` з помилкою `Invalid expression` у блоках `state` і `plan`.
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

- Попередні версії стану зберігаються 90 днів: правило `noncurrent_version_expiration` у модулі storage.
- Для копії стану модуль storage створює бакет `<name>-state-replica` в іншому регіоні ЄС і в окремому проєкті.
- Копіювання в цей бакет ще не налаштоване. Кандидат: ресурс `nebius_storage_v1_transfer`, якому потрібні ключі обох бакетів. Підключається разом із середовищами (T032).

## Перший запуск

Бакет стану не може зберігати стан до того, як його створено.

1. Застосувати `cluster` з локальним станом (без блоку `backend`), уже з увімкненим шифруванням.
2. Додати блок `backend "s3"` і виконати `tofu init -migrate-state`.
3. Переконатися, що об'єкт з'явився в бакеті, і видалити локальні файли стану.

## Відновлення

- Зіпсований стан: повернути попередню версію об'єкта в бакеті.
- Втрачений регіон: направити `backend` на копію в іншому регіоні (після того, як копіювання налаштоване).

## Не перевірено

Шифрування й читання зашифрованого стану `cluster` з `services` перевірено локально на `terraform_data` з локальним станом. Без хмарного облікового запису не перевірено: блокування `use_lockfile` в Object Storage Nebius (потрібні умовні записи S3), сумісність контрольних сум S3 з OpenTofu та перенесення локального стану в бакет.
