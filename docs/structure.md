# Структура репозиторію

Цей файл визначає, де лежить кожен файл. Шляхи в `tasks.md` відповідають йому. Число праворуч означає етап, на якому файл або каталог з'являється вперше.

## Верхній рівень

```text
├── .github/        # GitHub Actions і шаблон pull request
├── .specify/       # принципи й шаблони Spec Kit
├── .claude/        # навички, ролі й правила агентів
├── specs/          # вимоги, плани й задачі етапів 001–009
├── infra/          # OpenTofu: усе, що створюється в хмарі
├── talos/          # конфігурація вузлів
├── clusters/       # що й якої версії стоїть у кожному профілі
├── platform/       # сторонні сервіси кластера
├── apps/           # сервіси платформи з нашим кодом або конфігурацією
├── images/         # образи без власного коду
├── serving/        # моделі: каталог, чарт, ваги, розклад
├── assistants/     # один каталог на відділ
├── policies/       # правила Kyverno й Cilium із тестами
├── observability/  # вміст моніторингу: панелі, цілі, правила
├── scripts/        # команди, які викликає Makefile або CI
├── tests/          # автоматичні перевірки за темами
└── docs/           # документація
```

Новий каталог верхнього рівня додається лише разом зі зміною цього файлу. Кожен каталог верхнього рівня, крім прихованих, має короткий `README.md`.

## Куди класти

| Що створюється | Місце | Приклад |
| --- | --- | --- |
| Хмарний ресурс | `infra/modules/<назва>/` | `infra/modules/dns/` |
| Значення середовища | `infra/envs/<середовище>/` | `infra/envs/prod/cluster/` |
| Сторонній сервіс | `platform/<група>/<назва>/` | `platform/data/postgres/` |
| Сервіс із нашим кодом | `apps/<назва>/` | `apps/indexer/` |
| Образ без власного коду | `images/<назва>/` | `images/demo-data/` |
| Модель | `serving/catalog/<профіль>/<назва>.yaml` | `serving/catalog/prod/qwen-shared.yaml` |
| Асистент відділу | `assistants/<відділ>/` | `assistants/support/` |
| Увімкнення сервісу в профілі | `clusters/<профіль>/apps/<назва>.yaml` | `clusters/local/apps/postgres.yaml` |
| Правило кластера | `policies/<тема>/` | `policies/pods/` |
| Панель, ціль або алерт | `observability/<вид>/` | `observability/alerts/cost.yaml` |
| Роль агента | `.claude/agents/<роль>.md` і рядок у `docs/ownership.md` | `.claude/agents/code-reviewer.md` |
| Правило для агентів | `.claude/rules/<тема>.md` | `.claude/rules/go.md` |
| Команда | ціль у `Makefile` і файл у `scripts/<група>/` | `scripts/local/doctor.sh` |
| Перевірка сервісу | `tests/<тема>/` | `tests/gateway/routing_test.py` |
| Інструкція для чергового | `docs/runbooks/<дія>.md` | `docs/runbooks/rollback.md` |
| Результат перевірки на Nebius | `docs/verification/<тема>.md` | `docs/verification/deepseek.md` |

Три випадки, які легко сплутати:

- `platform/monitoring/` встановлює Prometheus і Grafana, а `observability/` містить панелі та правила для них.
- `platform/` описує сервіс, а `clusters/` вирішує, у якому профілі він працює.
- Модульні тести коду лежать поруч із кодом, тести політик і алертів поруч із правилами. У `tests/` лежать перевірки працюючої платформи.

## Склад сервісу в `platform/`

```text
platform/<група>/<назва>/
├── Chart.yaml            # версія стороннього чарта
├── Chart.lock            # якщо чарт має залежності
├── values.yaml           # спільні значення
├── values-<профіль>.yaml # лише відмінності профілю
├── templates/            # власні маніфести, якщо потрібні
├── files/                # файли для ConfigMap (посилання на observability/) і скриптів запуску
├── network-policy.yaml   # дозволені напрямки
└── README.md             # навіщо сервіс, від чого залежить, як перевірити
```

## Склад сервісу в `apps/`

```text
apps/<назва>/
├── cmd/                  # точки входу
├── internal/             # код і модульні тести
├── chart/                # чарт сервісу
├── network-policy.yaml   # directions of a service that has no chart yet
├── go.mod                # лише сервіси на Go
├── go.sum                # лише сервіси на Go
├── Dockerfile
└── README.md
```

Сервіси без власного коду, такі як шлюз, мають лише конфігурацію, `chart/` і `README.md`.

## Склад профілю в `clusters/`

```text
clusters/<профіль>/
├── root.yaml             # перший застосунок Argo CD
├── apps/                 # один файл на сервіс: версія й значення
├── policies.yaml         # винятки профілю для подів
└── image-policies.yaml   # винятки профілю для образів (лише там, де є свій реєстр)
```

## Назви

- Каталоги й файли: англійською, малими літерами, слова через дефіс. Код Go і тести використовують підкреслення там, де цього вимагає мова.
- Один файл описує одну річ: модель, алерт для однієї теми, застосунок.
- Назва сервісу однакова в `platform/` або `apps/`, `clusters/*/apps/` і `docs/`.
- Тести мають назву `<тема>_test.<розширення>` і запускаються через `make test-<назва>`.

## Чого тут немає

- `.local/`: ключі, стан і кеш локального запуску. Каталог створюється автоматично й не потрапляє в Git.
- Секрети: їх немає в жодному репозиторії, перелік і місця зберігання описує [secrets.md](secrets.md).
- Реальні документи й значення prod. Вони лежать у приватному репозиторії конфігурації:

```text
ai-platform-config/
├── clusters/prod/        # адреси, розміри, домени
├── assistants/           # справжні інструкції відділів
└── infra/envs/prod/      # значення змінних без секретів
```

## Повне дерево

Стандартні файли сервісу з розділів вище тут не повторюються.

```text
├── .github/                               # GitHub Actions і шаблон pull request
│   ├── workflows/                         # 001 · перевірки, збірка, застосування
│   │   ├── checks.yml                     # 001
│   │   ├── cluster-ci.yml                 # 002
│   │   ├── image.yml                      # 001
│   │   ├── images-changed.yml             # 001
│   │   ├── infra-apply.yml                # 002
│   │   ├── infra-drift.yml                # 002
│   │   ├── infra.yml                      # 001
│   │   ├── manifests.yml                  # 002
│   │   ├── models.yml                     # 005
│   │   ├── nightly.yml                    # 001
│   │   └── restore-check.yml              # 004
│   ├── CODEOWNERS                         # 001
│   └── pull_request_template.md
├── .specify/                              # принципи й шаблони Spec Kit
├── .claude/                               # навички, ролі й правила агентів
│   ├── agents/                            # 001 · ролі агентів
│   ├── rules/                             # 001 · правила для агентів
│   ├── skills/                            # навички Spec Kit
│   └── settings.json                      # 001
├── specs/                                 # вимоги, плани й задачі етапів 001–009
├── infra/                                 # OpenTofu: усе, що створюється в хмарі
│   ├── envs/                              # 001 · по два стани на середовище: cluster і services
│   │   ├── local/                         # 003
│   │   │   └── services/                  # 003
│   │   ├── prod/                          # 001
│   │   │   ├── apply.sh                   # 001 · timed manual apply
│   │   │   ├── cluster/
│   │   │   ├── keycloak-bootstrap/    # 003
│   │   │   ├── services/
│   │   │   └── tests/                     # 009
│   │   │       └── relocation.tftest.hcl  # 009
│   │   └── README.md                      # 001
│   └── modules/                           # 001 · багаторазові модулі, без значень середовища
│       ├── datadog/                       # 004
│       ├── dns/                           # 001
│       ├── github/                        # 002
│       ├── iam/                           # 001
│       ├── keycloak/                      # 003
│       ├── keycloak-bootstrap/            # 003 · prod-only first admin step
│       ├── kms/                           # 003
│       ├── netbird/                       # 003
│       ├── network/                       # 001
│       ├── nodes/                         # 001
│       └── storage/                       # 001
│           └── retention.tf               # 004
├── talos/                                 # конфігурація вузлів
│   ├── ci/                                # 001
│   │   └── cluster.yaml                   # 001
│   ├── local/                             # 001
│   │   ├── cluster.yaml                   # 001
│   │   ├── kubelet.yaml                   # 002
│   │   └── registry-mirrors.yaml          # 001
│   └── prod/                              # 001
│       ├── README.md                          # 001
│       ├── all-nodes.yaml                     # 001
│       ├── controlplane.yaml                  # 001
│       ├── generate.sh                        # 001
│       ├── gpu-schematic.yaml                 # 001
│       └── gpu-worker.yaml                    # 001
├── clusters/                              # що й якої версії стоїть у кожному профілі
│   ├── ci/                                # 002
│   ├── local/                             # 002
│   │   ├── apps/                          # 002
│   │   │   └── example.yaml               # 002
│   │   ├── users.yaml                     # 003
│   │   └── users_test.py                  # 003
│   ├── local-lite/                        # 002
│   ├── prod/                              # 002
│   └── README.md                          # 001
├── platform/                              # сторонні сервіси кластера
│   ├── automation/                        # 006 · форми й фонові процеси
│   │   ├── argo-workflows/                # 006
│   │   ├── model-release/                 # 008
│   │   │   ├── rollback.yaml              # 008
│   │   │   └── workflow.yaml              # 008
│   │   ├── model-tests/                   # 008
│   │   │   ├── premerge.yaml              # 008
│   │   │   └── workflow.yaml              # 008
│   │   └── night-shift/                   # 006
│   │       ├── admission.yaml             # 006
│   │       ├── audit.yaml                 # 006
│   │       ├── rbac.yaml                  # 006
│   │       └── template.yaml              # 006
│   ├── data/                              # 001 · бази, диски, копії
│   │   ├── audit-archive/                 # 007 · daily archive job of the action log
│   │   ├── backup/                        # 004
│   │   ├── neo4j/                         # 007
│   │   ├── postgres/                      # 003
│   │   │   └── backup.yaml                # 004
│   │   ├── qdrant/                        # 007
│   │   └── storage/                       # 001
│   │       ├── local/                     # 001
│   │       └── prod/                      # 001
│   ├── delivery/                          # 002 · розгортання
│   │   ├── example/                       # 002 · приклад застосунку
│   │   └── argocd/                        # 002
│   │       └── waves.md                   # 002
│   ├── gpu/                               # 005 · картки й масштабування
│   │   ├── cluster-autoscaler/            # 006
│   │   │   ├── priorities.yaml            # 006
│   │   │   ├── values-local.yaml          # 006
│   │   │   └── values-prod.yaml           # 006
│   │   ├── fake-gpu/                      # 005
│   │   ├── gpu-operator/                  # 005
│   │   └── keda/                          # 006
│   ├── monitoring/                        # 004 · метрики, журнали, алерти
│   │   ├── access-log/                    # 004
│   │   ├── alertmanager/                  # 004
│   │   ├── datadog/                       # 004
│   │   ├── grafana/                       # 004
│   │   ├── langfuse/                      # 004
│   │   ├── loki/                          # 004
│   │   └── prometheus/                    # 004
│   ├── network/                           # 001 · мережа й вхід
│   │   ├── cilium/                        # 001
│   │   └── ingress/                       # 002
│   └── security/                          # 002 · доступ, секрети, політики
│       ├── admin-access/                  # 003
│       │   ├── admission.yaml             # 003
│       │   └── role.yaml                  # 003
│       ├── agent-access/                  # 007
│       │   └── role.yaml                  # 007
│       ├── external-secrets/              # 003
│       ├── keycloak/                      # 003
│       ├── kyverno/                       # 002
│       └── openbao/                       # 003
├── apps/                                  # сервіси платформи з нашим кодом або конфігурацією
│   ├── agent/                             # 007 · контейнер агента для коду
│   │   ├── README.md                      # 007
│   │   ├── Dockerfile                     # 007
│   │   ├── smoke_test.sh                  # 007
│   │   ├── container/                     # 007 · compose, egress proxy, sign-in and pinned packages
│   │   ├── config/                        # 007
│   │   │   └── AGENTS.md                  # 007
│   │   ├── plugins/                       # 007
│   │   │   └── loop-guard/                # 007
│   │   │   └── action-log/                # 007
│   │   │   └── token-refresh/             # 007
│   │   └── token/                         # 007
│   ├── gateway/                           # 005 · єдиний вхід до моделей
│   │   ├── file-limits/                   # 007
│   │   ├── affinity.yaml                  # 005
│   │   ├── auth.yaml                      # 005
│   │   ├── cache-salt.yaml                # 005
│   │   ├── canary.yaml                    # 008
│   │   ├── fallback.yaml                  # 005
│   │   ├── limits.yaml                    # 005
│   │   ├── metrics.yaml                   # 006
│   │   ├── night-routes.yaml              # 006
│   │   ├── queue.yaml                     # 005
│   │   ├── routes.yaml                    # 005
│   │   ├── semantic-cache.yaml            # 005
│   │   ├── tracing.yaml                   # 008
│   │   └── unique-keys.lua                # 005
│   ├── indexer/                           # 007 · індексація документів і граф
│   │   ├── chart/                         # 007 · local indexer, embeddings and database
│   │   ├── cmd/                           # 007
│   │   │   ├── main.go                    # 007
│   │   │   ├── metrics.go                 # 007
│   │   │   ├── summaries.go               # 007
│   │   │   └── versions.go                # 007
│   │   ├── smoke_test.sh                  # 007
│   │   └── internal/                      # 007
│   │       ├── connectors/                # 007
│   │       ├── gaps/                      # 007
│   │       ├── graph/                     # 007
│   │       ├── lexical/                   # 007 · keyword terms, copied in mcp-servers search
│   │       ├── reconcile/                 # 007
│   │       ├── summaries/                 # 007
│   │       ├── uploads/                   # 007
│   │       └── versions/                  # 007
│   ├── librechat/                         # 007 · чат
│   │   ├── chart/                         # 007
│   │   ├── feedback/                      # 008
│   │   │   └── values.yaml                    # 008
│   │   ├── assistants.yaml                # 007 · generated from assistants/
│   │   ├── audio.yaml                     # 007
│   │   ├── config.yaml                    # 007
│   │   └── render_assistants.py           # 007
│   ├── mcp-servers/                       # 007 · інструменти для моделей
│   │   ├── chart/                         # 007 · local search and calc
│   │   ├── cmd/                           # 007
│   │   │   ├── actions/                   # 007
│   │   │   │   └── main.go                # 007
│   │   │   ├── audit/                     # 007 · action log
│   │   │   │   └── main.go                # 007
│   │   │   ├── calc/                      # 007
│   │   │   │   └── main.go                # 007
│   │   │   ├── graph/                     # 007
│   │   │   │   └── main.go                # 007
│   │   │   ├── infra/                     # 007
│   │   │   │   └── main.go                # 007
│   │   │   └── search/                    # 007
│   │   │       └── main.go                # 007
│   │   ├── smoke_test.sh                  # 007
│   │   └── internal/                      # 007
│   │       ├── actions/                   # 007
│   │       ├── audit/                     # 007
│   │       ├── auth/                      # 007
│   │       ├── calc/                      # 007
│   │       ├── graph/                     # 007
│   │       ├── infra/                     # 007
│   │       ├── oauth/                     # 007
│   │       ├── redact/                    # 007
│   │       ├── release/                   # 008
│   │       └── search/                    # 007
│   ├── queue/                             # 005 · fair queue between departments, in front of the gateway
│   │   ├── chart/                         # 005
│   │   ├── cmd/                           # 005
│   │   │   └── main.go                    # 005
│   │   ├── internal/                      # 005
│   │   │   ├── fair/                      # 005 · scheduling and limits
│   │   │   ├── identity/                  # 005 · department from the verified token
│   │   │   └── proxy/                     # 005 · pass-through and metrics
│   │   ├── Dockerfile                     # 005
│   │   ├── README.md                      # 005
│   │   ├── go.mod                         # 005
│   │   ├── go.sum                         # 005
│   │   └── smoke_test.sh                  # 005
│   └── nebius-autoscaler/                 # 001 · адаптер для серверів із GPU
│       ├── cmd/                           # 001
│       │   └── main.go                    # 001
│       ├── internal/                      # 001
│       │   └── provider/                  # 001
│       │       ├── provider_test.go       # 001
│       │       └── template.go            # 001
│       └── Dockerfile                     # 001
├── images/                                # образи без власного коду
│   ├── demo-data/                         # 001
│   │   ├── documents/                     # 001 · вигадані документи
│   │   ├── questions/                     # 007 · питання й очікувані відповіді
│   │   ├── questions_test.py              # 007
│   │   ├── Dockerfile                     # 001
│   │   ├── README.md                      # 001
│   │   └── smoke_test.sh                  # 001
│   └── local-model/                       # 001
│       ├── Dockerfile                     # 001
│       ├── README.md                      # 001
│       └── smoke_test.sh                  # 001
├── serving/                               # моделі: каталог, чарт, ваги, розклад
│   ├── catalog/                           # 005 · один файл на модель
│   │   ├── local/                         # 005
│   │   ├── prod/                          # 005
│   │   ├── tests/                         # 005
│   │   ├── licenses.yaml                  # 005
│   │   ├── gpu-types.yaml                 # 009
│   │   └── schema.json                    # 005
│   ├── bench/                             # 005 · заміри швидкості й ціни
│   │   ├── tests/                         # 005
│   │   ├── colab.ipynb                    # 005
│   │   ├── matrix.json                    # 005
│   │   ├── report.py                      # 005
│   │   ├── requirements.txt               # 005
│   │   └── run.py                         # 005
│   ├── chart/                             # 005
│   │   ├── Chart.yaml                     # 005
│   │   ├── values.yaml                    # 005
│   │   ├── files/                         # 006
│   │   │   └── warmup.py                  # 006 · symlink to ../../warmup/warmup.py
│   │   └── templates/                     # 005
│   │       ├── deployment.yaml            # 005
│   │       ├── network-policy.yaml        # 005
│   │       ├── service.yaml               # 005
│   │       └── scaledobject.yaml          # 006
│   ├── warmup/                            # 006
│   │   ├── README.md                      # 006
│   │   ├── render.py                      # 006 · department prompts for the warm-up
│   │   └── warmup.py                      # 006
│   ├── weights/                           # 005
│   ├── README.md                          # 005
│   ├── prices.yaml                        # 006
│   ├── prompt-order.md                    # 005
│   └── schedule.yaml                      # 006
├── assistants/                            # один каталог на відділ
│   ├── tests/                             # 007 · перевірка описів асистентів
│   ├── accounting/
│   ├── development/
│   ├── hr/
│   ├── management/
│   ├── marketing/
│   ├── product/
│   ├── sales/
│   └── support/
├── policies/                              # правила Kyverno й Cilium із тестами
│   ├── images/                            # 002
│   │   ├── tests/                         # 002
│   │   ├── own-images.yaml                # 002
│   │   └── public-images.yaml             # 002
│   ├── network/                           # 003
│   │   └── default-deny.yaml              # 003
│   ├── pods/                              # 003
│   │   └── tests/                         # 003
│   ├── release/                           # 008
│   │   ├── tests/                         # 008
│   │   ├── model-release-workflows.yaml   # 008
│   │   └── model-rollback-sync.yaml       # 008
│   └── secrets/                           # 003
├── observability/                         # вміст моніторингу: панелі, цілі, правила
│   ├── alerts/                            # 004
│   │   ├── tests/                         # 004
│   │   │   ├── alerts_test.py                 # 004
│   │   │   ├── backup_test.yaml               # 004
│   │   │   ├── cache_test.yaml                # 005
│   │   │   ├── platform_test.yaml             # 004
│   │   │   ├── index_test.yaml                # 007
│   │   │   ├── models_test.yaml               # 006
│   │   │   ├── requirements.txt               # 004
│   │   │   ├── model_not_ready_test.yaml      # 006
│   │   │   └── cost_test.yaml             # 009
│   │   ├── backup.yaml                    # 004
│   │   ├── cache.yaml                     # 005
│   │   ├── cost.yaml                      # 009
│   │   ├── index.yaml                     # 007
│   │   ├── models.yaml                    # 006
│   │   └── platform.yaml                  # 004
│   ├── dashboards/                        # 004
│   ├── slo/                               # 004
│   └── README.md                          # 004
├── scripts/                               # команди, які викликає Makefile або CI
│   ├── backup/                            # 004 · перевірка копій
│   │   └── restore-check.sh               # 004
│   ├── checks/                            # 001 · перевірки репозиторію
│   │   ├── gpu-budget.py                  # 005
│   │   ├── disaster_runbook_test.py       # 009
│   │   ├── stage_summary_test.py          # 009
│   │   ├── infra_policy.py                # 001
│   │   ├── infra_policy.rego              # 001
│   │   ├── infra_policy_test.py           # 001
│   │   ├── runbooks.py                    # 004
│   │   ├── structure.py                   # 001
│   │   ├── local_runbook_test.py          # 001
│   │   └── structure_test.py              # 001
│   ├── ci/                                # 001 · лише для GitHub Actions
│   │   ├── changed-images.py              # 001
│   │   ├── changed_images_test.py         # 001
│   │   ├── image_publish_test.py          # 001
│   │   ├── nightly_test.py                # 001
│   │   ├── deploy.sh                      # 002
│   │   ├── infra.sh                       # 002
│   │   ├── manifests.py                       # 002
│   │   ├── requirements.txt                   # 002
│   │   └── image.sh                       # 002
│   ├── local/                             # 001 · запуск на комп'ютері
│   │   ├── bootstrap-secrets.sh           # 003
│   │   ├── bootstrap_secrets_test.sh      # 003
│   │   ├── demo.sh                        # 007
│   │   ├── demo_scenario.py               # 007
│   │   ├── chat-images.sh                 # 007
│   │   ├── chat-secrets.sh                # 007
│   │   ├── chat_secrets_test.sh           # 007
│   │   ├── dev.sh                         # 002
│   │   ├── doctor.sh                      # 001
│   │   ├── down.sh                        # 001
│   │   ├── git.sh                         # 002
│   │   ├── keys.sh                        # 003
│   │   ├── purge.sh                       # 001
│   │   ├── local_services_test.sh         # 002
│   │   ├── realm.sh                       # 003
│   │   ├── realm_test.sh                  # 003
│   │   ├── registry.sh                    # 002
│   │   ├── s3.sh                          # 004
│   │   ├── s3_test.sh                     # 004
│   │   ├── up.sh                          # 001
│   │   └── up_test.sh                     # 002
│   ├── models/                            # 008 · випуск моделей
│   │   ├── compare.py                     # 008
│   │   ├── compare_test.py                # 008
│   │   ├── canary.py                      # 008
│   │   ├── premerge.py                    # 008
│   │   ├── rollback.py                    # 008
│   │   └── promote.sh                     # 008
│   └── reports/                           # 002 · звіти
│       ├── cost.py                        # 009
│       └── dora.py                        # 002
├── tests/                                 # автоматичні перевірки за темами
│   ├── access/                            # 003
│   │   ├── admin_access_test.sh           # 003
│   │   ├── groups_test.py                 # 003
│   │   └── threat_model_test.py           # 003
│   ├── agent/                             # 007
│   │   ├── loop_test.ts                   # 007
│   │   ├── audit_test.py                  # 007
│   │   └── safety_test.py                 # 007
│   ├── backup/                            # 004
│   │   ├── audit_archive_test.py          # 007
│   │   ├── restore_mongo_test.sh          # 007
│   │   ├── restore_test.sh                # 004
│   │   └── retention_test.sh              # 004
│   ├── chaos/                             # 009
│   │   ├── README.md                      # 009
│   │   ├── component_stop_script_test.py  # 009
│   │   └── component_stop_test.sh         # 009
│   ├── chat/                              # 007
│   │   ├── actions_test.py                # 007
│   │   ├── chat_test.py                   # 007
│   │   └── demo_test.py                   # 007 · offline part of make demo
│   ├── ci/                                # 002
│   │   ├── infra_apply_test.sh                # 002
│   │   ├── restore_check_test.sh              # 004
│   │   ├── fork_secrets_test.py               # 002
│   │   ├── manifests_test.py                  # 002
│   │   └── fixtures/                          # 002
│   ├── cluster/                           # 001
│   │   ├── infra_timed_apply_test.sh      # 001
│   │   └── local_test.sh                  # 001
│   ├── cost/                              # 009
│   │   └── no_block_test.py               # 009
│   ├── disaster/                          # 009
│   │   ├── README.md                      # 009
│   │   ├── full_script_test.py            # 009
│   │   └── full_test.sh                   # 009
│   ├── e2e/                               # 002
│   │   ├── chat_demo.py                   # 007 · live sign-in and department search
│   │   ├── chat_demo_test.py              # 007 · stub test of chat_demo.py
│   │   └── demo_test.sh                   # 002
│   ├── gateway/                           # 005
│   │   ├── access_log_test.py             # 004
│   │   ├── demand_test.py                 # 006
│   │   ├── night_routes_test.py           # 006
│   │   ├── fallback_test.py               # 005
│   │   ├── reasoning_mode_test.py         # 005
│   │   ├── unique_keys_test.py            # 005
│   │   ├── render.py                      # 005
│   │   └── routing_test.py                # 005
│   ├── gitops/                            # 002
│   │   ├── drift_test.sh                  # 002
│   │   ├── drift_live.sh                  # 002
│   │   ├── drift_live_test.py             # 002
│   │   ├── fake_gpu_test.py               # 005
│   │   ├── example_app_test.sh            # 002
│   │   ├── ingress_test.sh                # 002
│   │   ├── keda_test.sh                   # 006
│   │   ├── argocd_test.sh                 # 002
│   │   ├── postgres_test.sh               # 003
│   │   ├── neo4j_test.py                  # 007
│   │   ├── external_secrets_test.sh       # 003
│   │   ├── keycloak_test.sh               # 003
│   │   ├── loki_test.sh                   # 004
│   │   └── rollback_test.sh               # 002
│   ├── images/                            # 001
│   │   ├── cluster_images_test.sh         # 001
│   │   └── verify_test.sh                 # 001
│   ├── knowledge/                         # 007
│   │   ├── harness.py                     # 007 · shared fakes of the knowledge tests
│   │   ├── graph_test.py                  # 007
│   │   ├── index_test.py                  # 007
│   │   ├── leak_test.py                   # 007
│   │   ├── local_profile_test.py          # 007
│   │   └── local_search_test.py           # 007
│   ├── load/                              # 009
│   │   ├── README.md                      # 009
│   │   ├── model.md                       # 009
│   │   ├── evaluate.py                    # 009
│   │   ├── run.sh                         # 009
│   │   ├── workday.js                     # 009
│   │   └── workday_test.py                # 009
│   ├── network/                           # 003
│   │   ├── assistants_test.sh             # 007
│   │   ├── monitoring_test.sh             # 004
│   │   ├── policies_test.sh               # 003
│   │   ├── release_test.sh                # 008
│   │   ├── scaling_test.sh                # 006
│   │   └── serving_test.sh                # 005
│   ├── observability/                     # 004
│   │   ├── grafana_test.sh                # 004
│   │   ├── loki_scrape_test.py            # 004
│   │   ├── prometheus_test.sh             # 004
│   │   ├── no_prompts_chat_test.py        # 007
│   │   └── no_prompts_test.py             # 004
│   ├── quality/                           # 008
│   │   ├── sets/                              # 008 · набори питань
│   │   ├── grading.py                         # 008
│   │   ├── grading_test.py                    # 008
│   │   ├── judge.py                           # 008
│   │   ├── judge_test.py                      # 008
│   │   ├── calibrate.py                       # 008
│   │   ├── calibrate_test.py                  # 008
│   │   ├── calibration/                       # 008
│   │   ├── set.schema.json                    # 008
│   │   ├── sets_test.py                       # 008
│   │   ├── retrieval.py                       # 008
│   │   ├── retrieval_test.py                  # 008
│   │   ├── assistant.py                       # 008
│   │   ├── assistant_test.py                  # 008
│   │   ├── run.py                             # 008
│   │   ├── run_test.py                        # 008
│   │   └── result.schema.json             # 008
│   ├── release/                           # 008
│   │   ├── fixtures/                      # 008
│   │   ├── admission_test.py              # 008
│   │   ├── canary_test.py                 # 008
│   │   ├── fixtures_test.py               # 008
│   │   ├── premerge_test.py               # 008
│   │   ├── rollback_test.py               # 008
│   │   └── trace_test.py                  # 008
│   ├── scaling/                           # 006
│   │   ├── README.md                      # 006
│   │   ├── metrics_test.py                # 006
│   │   ├── night_shift_test.py            # 006
│   │   ├── nodes_test.sh                  # 006
│   │   ├── scale_script_test.py           # 006 · offline run of scale_test.js
│   │   ├── scale_test.js                  # 006
│   │   └── schedule_test.py               # 006
│   ├── secrets/                           # 003
│   │   └── unseal_test.sh                 # 003
│   └── serving/                           # 005
│       ├── gpu_types_test.py              # 009
│       └── gpu_sharing_test.sh            # 005
├── docs/                                  # документація
│   ├── runbooks/                          # 001 · інструкції для чергового
│   │   ├── add-assistant.md               # 007
│   │   ├── add-model.md                   # 005
│   │   ├── admin-access.md                # 003
│   │   ├── backup-stale.md                # 004
│   │   ├── disaster-recovery.md           # 009
│   │   ├── gpu-idle.md                    # 004
│   │   ├── index-behind.md                # 007
│   │   ├── gpu-pools.md                   # 006
│   │   ├── infra-apply.md                 # 002
│   │   ├── local.md                       # 001
│   │   ├── model-cache.md                 # 005
│   │   ├── model-not-ready.md             # 006
│   │   ├── model-queue.md                 # 006
│   │   ├── model-rollback.md              # 008
│   │   ├── packages.md                    # 001
│   │   ├── quality-feedback.md            # 008
│   │   ├── rollback.md                    # 002
│   │   ├── service-unavailable.md         # 004
│   │   └── upgrade.md                     # 002
│   ├── verification/                      # 001 · результати перевірок на Nebius
│   │   ├── comparison.md                  # 009
│   │   ├── deepseek.md                    # 001
│   │   ├── disaster-recovery.md           # 009
│   │   ├── gpu-sharing.md                 # 005
│   │   ├── knowledge-quality.md           # 007
│   │   ├── model-performance.md           # 005
│   │   ├── model-quality.md               # 005
│   │   ├── model-release.md               # 008
│   │   ├── nebius-access.md               # 003
│   │   ├── nebius-alerts.md               # 004
│   │   ├── nebius-autoscaler.md           # 001
│   │   ├── nebius-backup.md               # 004
│   │   ├── nebius-csi.md                  # 001
│   │   ├── nebius-gitops.md               # 002
│   │   ├── pilot.md                       # 009
│   │   ├── summary.md                     # 009
│   │   └── warmup-log.md                  # 006
│   ├── conventions.md                     # 001
│   ├── ownership.md                       # 001
│   ├── delivery.md                        # 002
│   ├── load-report.md                     # 009
│   ├── local-resources.md                 # 001
│   ├── model-release.md                   # 008
│   ├── onboarding.md                      # 009
│   ├── postmortem-template.md             # 004
│   ├── secrets.md                         # 003
│   ├── structure.md                       # 001
│   └── threat-model.md                    # 003
├── .gitignore
├── .pre-commit-config.yaml
├── .yamllint.yaml
├── CLAUDE.md                              # правила для агента
├── Makefile                               # єдина точка запуску команд
├── README.md                              # опис і запуск
├── mise.lock                              # 001 · контрольні суми інструментів
├── mise.toml                              # версії інструментів
└── renovate.json                          # оновлення версій
```
