# Tasks: Моніторинг, алерти й резервні копії

**Input**: [spec.md](./spec.md), [plan.md](./plan.md), [research.md](./research.md)

`[P]` означає, що задачу можна виконувати паралельно. `[US1]` вказує на сценарій зі spec.md. Тести пишуться першими.

## Phase 1: Setup

- [x] T001 Описати перелік показників і їхні назви в `observability/README.md`

## Phase 2: Foundational

Блокує всі сценарії нижче.

- [x] T002 Запустити SeaweedFS у Docker поруч із кластером на окремому томі; `make local-down` його не видаляє, для цього є `make local-purge`; у `scripts/local/s3.sh`
- [x] T003 Описати мережеві правила сервісів етапу й перевірити дозволений і заборонений напрямок: `tests/network/monitoring_test.sh`

## Phase 3: User Story 1 - Стан платформи видно (P1)

**Goal**: Черговий відкриває одну панель і бачить доступність, затримки, GPU та черги.

**Independent Test**: Надіслати тестове навантаження й побачити його на панелі.

- [x] T004 [US1] Написати тест, що контрольна фраза, надіслана тестовому сервісу, не потрапляє в журнали й метрики, у `tests/observability/no_prompts_test.py`
- [ ] T005 [US1] Розгорнути Prometheus і Grafana з входом через Keycloak у `platform/monitoring/prometheus/` та `platform/monitoring/grafana/`
- [ ] T006 [US1] Розгорнути Loki для журналів local у `platform/monitoring/loki/`
- [x] T007 [US1] Описати панелі як код у `observability/dashboards/`
- [x] T008 [US1] Описати агент Datadog і вимкнути збір текстів у `platform/monitoring/datadog/`
- [ ] T009 [P] [US1] Розгорнути Langfuse з ClickHouse, Valkey і S3 у `platform/monitoring/langfuse/`; строк 30 днів задати через TTL ClickHouse і правило S3
- [ ] T010 [US1] Зберігати журнал доступу без текстів 12 місяців у S3: `platform/monitoring/access-log/`

## Phase 4: User Story 2 - Алерт веде до дії (P1)

**Goal**: Черговий отримує лише алерти, які потребують дії, і в кожному є посилання на інструкцію.

**Independent Test**: Зупинити сервіс і перевірити, що надійшов один алерт із посиланням.

- [x] T011 [US2] Написати тести правил алертів у `observability/alerts/tests/`
- [x] T012 [US2] Описати цілі доступності 99% у робочий час і затримок у `observability/slo/`
- [x] T013 [US2] Описати правила алертів Prometheus у `observability/alerts/platform.yaml`
- [x] T014 [US2] Налаштувати Alertmanager: у робочий час черговому, уночі лише GPU без потреби, решта задачею в Jira, групування за сервісом, тестовий отримувач у local, у `platform/monitoring/alertmanager/`
- [x] T015 [US2] Описати ті самі алерти для Datadog у `infra/modules/datadog/`
- [x] T029 [US2] Обмежити сповіщення Datadog робочим часом і заводити задачу в Jira вночі (US2.2) у `infra/modules/datadog/`, до підключення модуля в `infra/envs/prod`
- [x] T016 [US2] Написати інструкцію для кожного алерту в `docs/runbooks/`
- [x] T017 [P] [US2] Перевіряти в CI, що кожен алерт має чинне посилання: `scripts/checks/runbooks.py`

## Phase 5: User Story 3 - Дані відновлюються з копії (P1)

**Goal**: Копії баз створюються кожні 6 годин, а раз на тиждень одна з них автоматично відновлюється. Старі копії видаляються за розкладом.

**Independent Test**: Видалити базу й відновити її в другому кластері.

- [x] T018 [US3] Write the restore test in `tests/backup/restore_test.sh`: one copy each of PostgreSQL, OpenBao and MongoDB restored with the runbook commands and compared by control records. `make test-restore` runs it between two temporary PostgreSQL servers with stub OpenBao and MongoDB (needs PostgreSQL server binaries)
- [x] T019 [US3] Написати тест: прострочені копії видаляються, обліковий запис копій не може видаляти, у `tests/backup/retention_test.sh`
- [x] T020 [US3] Налаштувати логічні копії PostgreSQL у префікси `6h/`, `daily/`, `weekly/` без архіву журналів у `platform/data/postgres/backup.yaml`
- [x] T021 [P] [US3] Налаштувати копії OpenBao в `platform/data/backup/`; копії MongoDB додає етап 007
- [x] T022 [US3] Описати строки зберігання й заборону видалення в `infra/modules/storage/retention.tf` і `scripts/local/s3.sh`
- [ ] T023 [US3] Щотижня створювати тимчасовий кластер на Nebius через `.github/workflows/restore-check.yml`; відновлення виконує завдання всередині кластера, запускач отримує лише «успіх» або «помилка»; у local `scripts/backup/restore-check.sh` запускає `make test-restore`
- [x] T024 [US3] Додати алерт на вік копії в `observability/alerts/backup.yaml`

## Phase 6: Polish & Cross-Cutting Concerns

- [x] T025 Додати шаблон розбору інциденту в `docs/postmortem-template.md`

## Phase 7: Перевірка на Nebius

Потребує облікового запису й бюджету. Не входить в умову завершення етапу.


## Phase 8: User Story 4 - Model usage and estimated cost are visible (P2)

**Goal**: The team sees requests, errors, latency, tokens, time to first token and estimated cost by department.

**Independent Test**: Send requests with tokens of two departments on the demo cluster and see them separately on the dashboard.

- [x] T030 [US4] Add the gateway token and cost indicators and the department, route and model labels to `observability/README.md`
- [x] T031 [US4] Extend `observability/dashboards/dashboards_test.py` for the gateway dashboard: required panels, allowed labels and panel types, and the estimate label on cost
- [x] T032 [US4] Send the department from the verified token group as a metric label in `apps/gateway/metrics.yaml`
- [x] T033 [US4] Add recording rules for the estimated cost by department, with tests, in `observability/alerts/cost-estimate.yaml`
- [x] T034 [US4] Describe the gateway dashboard with consistent units, layout and filters in `observability/dashboards/model-gateway.json`, and load it in `platform/monitoring/grafana/`
- [x] T035 [US4] Check in CI that every panel queries an existing metric: `scripts/checks/dashboard_metrics.py` with `observability/dashboards/metric-names.txt`
- [x] T036 [US4] Write the gateway dashboard test in `tests/observability/gateway_dashboard_test.sh`. `make test-gateway-dashboard` checks that every panel returns data for two departments on synthetic series

## Dependencies & Execution Order

- Етап залежить від: 002, 003.
- Setup, потім Foundational, далі сценарії в порядку фаз.
- У межах сценарію спершу тест, потім реалізація в порядку номерів; `[P]` можна брати паралельно.
- Polish виконується після всіх сценаріїв.

## Implementation Strategy

Перша корисна частина: сценарій 1 «Стан платформи видно». Після неї етап можна показувати, решта сценаріїв додається по одному.

Dependencies of User Story 4 (amendment 2026-12-30):

- T030 has no dependencies. T031 depends on T030.
- T032 depends on 005 T012. T033 depends on T030 and T032.
- T034 depends on T031; its department and cost panels also depend on T032 and T033.
- T035 depends on T034 and on a metric snapshot from a running gateway (005 T013).
- T036 depends on T005, T032, T034 and 005 T013.
