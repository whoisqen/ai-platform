# Власність на код

Кожен шлях має одну роль-виконавця. Виконавець задачі визначається за шляхом, указаним у ній. Відповідальна людина одна: `@whoisqen` ([CODEOWNERS](../.github/CODEOWNERS)). Агенти не є користувачами GitHub, тому в CODEOWNERS їх немає.

| Роль | Шляхи |
| --- | --- |
| `infra-engineer` | `infra/`, `talos/`, `tests/cluster/`, `tests/disaster/`, `tests/secrets/`, `tests/backup/` |
| `platform-engineer` | `platform/`, `clusters/`, `policies/`, `observability/`, `scripts/backup/`, `tests/access/`, `tests/network/`, `tests/observability/`, `tests/gitops/`, `tests/chaos/` |
| `service-developer` | `apps/`, `images/`, `tests/agent/`, `tests/chat/`, `tests/knowledge/`, `tests/gateway/` |
| `model-engineer` | `serving/`, `assistants/`, `scripts/models/`, `tests/serving/`, `tests/scaling/`, `tests/quality/`, `tests/release/`, `tests/load/` |
| `automation-engineer` | `.github/`, `scripts/checks/`, `scripts/ci/`, `scripts/local/`, `scripts/reports/`, `tests/ci/`, `tests/images/`, `tests/cost/`, `Makefile`, `mise.toml`, `mise.lock`, `renovate.json`, `.pre-commit-config.yaml`, `.yamllint.yaml`, `.gitignore` |
| `code-reviewer` | Перевіряє роботу всіх ролей; дрібні зауваження виправляє в окремій гілці за `.claude/rules/review.md` |
| Головна сесія | `specs/`, `.specify/`, `.claude/`, `CLAUDE.md`, `README.md`, `docs/structure.md`, `docs/conventions.md`, `docs/ownership.md` |

## Документація

Інші файли в `docs/` (`runbooks/`, `verification/`, звіти) пише роль, яка виконує задачу з цим файлом.

## Задача з кількома ролями

Якщо задача зачіпає шляхи різних ролей, її виконує роль основного шляху. Зміни в чужих шляхах перелічуються у звіті, а головна сесія віддає їх власнику.

## Спільні файли

`Makefile`, `mise.toml`, `mise.lock` і `.pre-commit-config.yaml` одночасно змінює лише один агент. Задачі, які їх зачіпають, паралельно не запускаються.
