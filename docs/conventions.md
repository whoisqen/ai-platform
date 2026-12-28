# Домовленості

## Тести

- Кожна перевірка запускається ціллю `make test-<назва>` у `Makefile`. Назва складається з малих латинських літер, цифр і дефісів.
- `make test` запускає всі цілі `test-*`, крім тестів образів і `test-cluster` (див. нижче). Список будується з `Makefile`, тому нову ціль не треба дописувати окремо.
- Правило цілі пишеться з назвою на початку рядка: `test-<назва>:`.
- Задача T023 етапу 001 називає команду `make infra-test`: ціллю є `test-infra`, а `infra-test` лишається її псевдонімом.
- `checks-test` запускає ті самі тести, що й `make test`, крім `test-infra*`. Тести `test-infra*` виконує `infra.yml` ціллю `infra-test`.
- Тести образів не входять ні в `make test`, ні в `checks-test`, бо потребують Docker і готових образів:
  - `test-images` перевіряє опубліковані образи й запускається окремо після публікації;
  - `test-local-model` і `test-demo-data` перевіряють уже зібрані локально образи (`LOCAL_MODEL_IMAGE` і `DEMO_DATA_IMAGE`, типово `local-model:dev` і `demo-data:dev`); `local-model` під час тесту займає до кількох гігабайтів пам'яті. У CI `image.yml` запускає `smoke_test.sh` образу після збірки amd64 і до публікації.
- `test-cluster` (`tests/cluster/local_test.sh`) піднімає й видаляє живий кластер у Docker, тому не входить ні в `make test`, ні в `checks-test` і не запускається в CI pull request. Запускається окремо.
- Кластером керують `make local`, `make local-down` і `make local-purge` з параметром `PROFILE` (`local`, `local-lite`, `ci`; типово `local`). `local` спершу виконує `doctor`.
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
