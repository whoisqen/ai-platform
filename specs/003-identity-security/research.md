# Research: Доступ, секрети й мережа

## Секрети: OpenBao

**Decision**: Вільна гілка Vault із тим самим API.

**Rationale**: Відкрита ліцензія, короткоживучі секрети.

**Alternatives considered**: Sealed Secrets тримають зашифровані значення в Git і не вміють їх міняти.

## Розпечатування

**Decision**: local: ключ у файлі поза Git. prod: KMS провайдера.

**Rationale**: Перезапуск не потребує людини.

**Alternatives considered**: Ручне розпечатування зупиняло б платформу після кожного перезапуску.

**Outcome (T007)**: KMS unavailable, static seal fallback used: OpenBao has no seal for Nebius KMS. The key is a file from Secret `openbao-unseal` on an encrypted system disk.

## Вхід без Keycloak

**Decision**: Доступ з однієї адреси тимчасово відкривається через OpenTofu, вхід за сертифікатами.

**Rationale**: Немає сервера, який простоює до аварії.

**Alternatives considered**: Окремий сервер WireGuard швидший, але його треба оплачувати й підтримувати.

## Неперевірене

- Підтримка KMS Nebius у OpenBao; запасний варіант: ключ у файлі на зашифрованому диску.
