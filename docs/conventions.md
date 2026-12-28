# Домовленості

## Тести

- Кожна перевірка запускається ціллю `make test-<назва>` у `Makefile`. Назва складається з малих латинських літер, цифр і дефісів.
- `make test` запускає всі цілі `test-*`. Список будується з `Makefile`, тому нову ціль не треба дописувати окремо.
- Правило цілі пишеться з назвою на початку рядка: `test-<назва>:`.
- Задача T023 етапу 001 називає команду `make infra-test`: ціллю є `test-infra`, а `infra-test` лишається її псевдонімом.
- Виняток: `test-images` перевіряє опубліковані образи, не входить у `make test` і запускається окремо після публікації.
- `checks-test` запускає всі тести, крім `test-infra*` і `test-images`. Тести `test-infra*` виконує `infra.yml` ціллю `infra-test`.
- Файли тестів мають назву `<тема>_test.<розширення>`, їх розміщення визначає [structure.md](structure.md).
- Перший тест сценарію додає свою ціль.

## Структура репозиторію

`make test-structure` запускає тести перевірки та `python3 scripts/checks/structure.py`. Перевірка читає [structure.md](structure.md) і виходить із кодом 1, якщо файл лежить не на місці.

## Версії інструментів

Після зміни версії в `mise.toml` виконати `mise lock --platform linux-x64,linux-arm64`, інакше CI зупиниться.

## Перевірки перед комітом

Хуки з `.pre-commit-config.yaml` вмикаються один раз на клон:

```bash
mise install
mise exec -- pre-commit install
```

Хуки `shellcheck`, `actionlint` і `gitleaks` беруть програми з `PATH`, тому під час `git commit` інструменти mise мають бути активовані (`mise activate`), або коміт робиться через `mise exec -- git commit`. Усі файли перевіряє `mise exec -- pre-commit run --all-files`.
