# OpenBao

Сховище секретів платформи з автоматичним розпечатуванням (003, T006). Чарт `openbao` 0.30.9, OpenBao 2.7.4, образ за digest, один сервер із raft. Реліз і простір імен: `openbao`.

## Залежить від

- Secret `openbao-unseal` із ключем розпечатування: його створює `scripts/local/keys.sh apply`, чарт його не містить.
- StorageClass для диска, API-сервера Kubernetes і DNS кластера.
- Для прикладу: CRD External Secrets і простір `postgres` ([external-secrets](../external-secrets/README.md)).

`make local` OpenBao не встановлює, а `clusters/<профіль>/apps/openbao.yaml` ще не додано.

## Встановлення в local

```bash
mise exec -- scripts/local/keys.sh apply
export KUBECONFIG=.local/ai-platform-local/kubeconfig
mise exec -- helm dependency build platform/security/openbao
mise exec -- helm upgrade --install openbao platform/security/openbao \
  --namespace openbao -f platform/security/openbao/values-local.yaml
```

Приклад `SecretStore` і `ExternalSecret` для `secret/postgres/example` вмикається `--set example.enabled=true` після встановлення External Secrets.

## Розпечатування

`local`, `local-lite` і `ci`: `seal "static"`, ключ у файлі `.local/openbao/unseal.key` (поза Git) і в Secret `openbao-unseal`. Після перезапуску пода людина не потрібна. Без `seal.config` чарт не рендериться. KMS для prod описує 003/T007: `values-prod.yaml` ще немає.

Втрата ключа робить дані нечитними. `keys.sh` не замінює наявний ключ ні у файлі, ні в кластері.

## Початкове налаштування

Self-init (`initialize` у `values.yaml`) виконується один раз, на порожньому сховищі: KV v2 у `secret/`, аудит, політики й ролі. Root-токен відкликається самим OpenBao, recovery-ключів немає.

Наслідки:

- Зміна ролей чи політик у Git на наявному сховищі **не застосовується**, і токена для ручної зміни немає. У local сховище створюють заново.
- Якщо self-init не вдався, OpenBao відмовляється розпечатуватися. Треба видалити StatefulSet і PVC `data-openbao-0` (усі дані) та встановити знову.

## Хто читає й пише секрети

| Роль | Хто входить | Політика | Права | Строк токена |
| --- | --- | --- | --- | --- |
| `external-secrets-postgres` | ServiceAccount `external-secrets-openbao` у `postgres` (токен видає External Secrets) | `external-secrets-postgres` | `read` на `secret/data/postgres/*` | 10 хв, найбільше 1 год |
| `secrets-writer` | ServiceAccount `openbao-writer` у `openbao` | `secrets-writer` | `create`, `update` на `secret/data/postgres/*`; `read`, `list` на `secret/metadata/postgres/*`; значень не читає | 10 хв |

Обидві ролі приймають лише токени з `aud: openbao`. Типова політика `default` дає токену тільки дії над собою. Політик на `sys/`, `auth/` і видалення секретів немає.

Поза OpenBao доступ визначають права Kubernetes, і аудит OpenBao їх не бачить:

- хто читає `Secret` у `postgres`, бачить доставлені значення;
- хто може видати токен `openbao-writer` або `external-secrets-openbao` (`serviceaccounts/token`), отримує права відповідної ролі;
- хто читає `Secret` `openbao-unseal` разом із диском, може розшифрувати все сховище. Це адміністратори кластера.

Записати значення (воно не потрапляє в аргументи команд):

```bash
token=$(kubectl -n openbao create token openbao-writer --audience openbao --duration 10m |
  kubectl -n openbao exec -i openbao-0 -- bao write -field=token auth/kubernetes/login role=secrets-writer jwt=-)
read -rs value
printf '%s\n%s' "$token" "$value" | kubectl -n openbao exec -i openbao-0 -- \
  sh -c 'read -r BAO_TOKEN; export BAO_TOKEN; bao kv put -mount=secret postgres/example password=-'
unset token value
```

Новий споживач потребує своєї політики й ролі в `values.yaml`, а для наявного сховища також його повторного створення.

## Аудит

Пристрій `audit "file" "stdout"` пише в stdout пода: кожен запит і відповідь, значення й токени як HMAC. Дивитися: `kubectl -n openbao logs openbao-0`. Ці журнали зникають разом із подом і ротацією; чи збирає їх Loki, не перевірено. Якщо аудит неможливо записати, OpenBao відхиляє запити.

## Мережа та безпека

- Вхід на 8200 лише з подів External Secrets; вихід лише DNS і API-сервер. Запис секретів іде через `kubectl exec`.
- **TLS вимкнено:** токени й значення між External Secrets і OpenBao передаються відкрито. Для prod потрібен сертифікат (не визначено, хто його видає).
- `ClusterRoleBinding` на `system:auth-delegator` потрібен для перевірки токенів через TokenReview.
- Injector, UI та інші компоненти чарта вимкнені.

## Перевірка

```bash
mise exec -- make test-secrets                  # без кластера: чарт із github.com і схеми Kubernetes
AIP_CONTAINER=1 mise exec -- make test-secrets  # ще й окремий контейнер Docker
AIP_LIVE=1 mise exec -- make test-secrets       # ще й живий кластер із OpenBao, External Secrets і прикладом
```

Контейнерна перевірка входить тестовими `userpass`-користувачами з тими самими політиками, тому вхід через Kubernetes, доставку в `Secret`, строк 5 хвилин, мережеві правила й межі ресурсів вона не перевіряє. На живому кластері нічого з цього ще не запускали.
