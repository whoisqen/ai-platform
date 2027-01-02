# Tasks: Чат, агент для коду й база знань

**Input**: [spec.md](./spec.md), [plan.md](./plan.md), [research.md](./research.md), [mcp-tools.md](./contracts/mcp-tools.md), [file-limits.md](./contracts/file-limits.md)

`[P]` означає, що задачу можна виконувати паралельно. `[US1]` вказує на сценарій зі spec.md. Тести пишуться першими.

## Phase 1: Setup

- [x] T001 Підготувати синтетичні документи й питання двох відділів у `images/demo-data/`

## Phase 2: Foundational

Блокує всі сценарії нижче.

- [x] T002 Реалізувати спільну перевірку токена у `apps/mcp-servers/internal/auth/` й окрему програму для кожного сервера у `apps/mcp-servers/cmd/{search,graph,actions,calc,infra}/main.go`
- [x] T003 Додати образи `indexer` і `mcp-servers` у пайплайн збірки
- [x] T004 Описати мережеві правила сервісів етапу й перевірити дозволений і заборонений напрямок: `tests/network/assistants_test.sh`

## Phase 3: User Story 1 - Чат відділу (P1)

**Goal**: Працівник входить і бачить асистента свого відділу без вибору моделі.

**Independent Test**: Увійти користувачем підтримки й отримати відповідь асистента.

- [ ] T005 [US1] Написати тести входу, асистента відділу, назви моделі у відповіді та кожного рядка `contracts/file-limits.md` у `tests/chat/chat_test.py`
- [ ] T006 [US1] Розгорнути LibreChat і MongoDB: токен на 15 хвилин оновлюється через Keycloak, вимкненому працівнику оновлення відмовлено; копії за розкладом етапу 004 з тестом `tests/backup/restore_mongo_test.sh`; у `apps/librechat/`
- [x] T007 [US1] Описати асистентів відділів для local у `assistants/`
- [x] T008 [US1] Configure in `apps/librechat/config.yaml` the limits of `contracts/file-limits.md` that LibreChat supports (10 files, 100 MB each, 128 MB in total, archives and executables refused), the 200 000 token text limit and history summarization. `make test-chat-config` checks the rendered configuration
- [ ] T009 [US1] Перевіряти на шлюзі ліміти, яких не підтримує LibreChat, у `apps/gateway/file-limits/`
- [ ] T010 [P] [US1] Підключити розшифрування аудіо зі згодою учасників і видаленням запису, у local на записаній відповіді, у `apps/librechat/audio.yaml`
- [x] T011 [US1] Додати калькулятор і читання таблиць кодом у `apps/mcp-servers/internal/calc/`
- [ ] T012 [US1] Повторити перевірку контрольної фрази через чат у `tests/observability/no_prompts_chat_test.py`

## Phase 4: User Story 2 - Пошук із правами (P1)

**Goal**: Асистент знаходить відповідь у документах компанії й показує джерело. Недоступний документ він не бачить.

**Independent Test**: Поставити однакове питання двома користувачами різних відділів.

- [x] T013 [US2] Написати набір перевірок витоків для пошуку, графа й зведень у `tests/knowledge/leak_test.py`
- [ ] T014 [US2] Розгорнути Qdrant в одному екземплярі: `platform/data/qdrant/`
- [x] T015 [US2] Реалізувати конектори Git і файлів за подією або опитуванням кожні 2 хвилини в `apps/indexer/internal/connectors/`
- [ ] T016 [US2] Реалізувати індексатор: черга подій у PostgreSQL, поділ, ембединги, групи доступу, позначка застарілого документа після 12 місяців, запити працівників раніше за індексацію, у `apps/indexer/cmd/main.go` та `apps/indexer/internal/`. Ембединг фрагмента кешується за хешем тексту, назвою й версією моделі (кеш зберігає лише вектор, групи доступу лишаються на записі документа); тест спочатку: після зміни одного абзацу модель викликається лише для нього
  - Deferred: priority of employee queries over indexing needs the gateway queue (005/T021), which does not exist yet. Until then the indexer sends small sequential batches and backs off on `429` and `503`.
- [ ] T017 [US2] Додавати завеликий документ із чату до тимчасового індексу, доступного лише власнику, у `apps/indexer/internal/uploads/`
- [x] T018 [US2] Реалізувати `search_docs` за `contracts/mcp-tools.md`: пошук за змістом і словами, реранкер, без реранкера або ембедингів пошук за словами, перевірка токена, у `apps/mcp-servers/internal/search/`
- [x] T019 [US2] Будувати вночі зведення, підсумки звернень і чернетки щоденних звітів із групами, спільними для всіх джерел, у `apps/indexer/internal/summaries/`
- [ ] T020 [US2] Передавати токен працівника з LibreChat на MCP-сервер: `apps/librechat/config.yaml`

## Phase 5: User Story 3 - Індекс завжди готовий (P2)

**Goal**: Нові документи з'являються до 5 хвилин, а перебудова індексу не зупиняє пошук.

**Independent Test**: Змінити документ, перебудувати індекс і безперервно надсилати запити.

- [x] T021 [US3] Написати тест оновлення й перемикання без простою в `tests/knowledge/index_test.py`
- [x] T022 [US3] Реалізувати версії індексу, контрольні питання перед перемиканням і вранці, відкат протягом 7 днів у `apps/indexer/internal/versions/`
- [x] T023 [P] [US3] Реалізувати конектори Confluence, Jira, CRM і helpdesk на записаних відповідях у `apps/indexer/internal/connectors/`
- [x] T024 [US3] Додати щонічну звірку документів і прав у `apps/indexer/internal/reconcile/`
- [x] T025 [US3] Додати алерти: затримка понад 15 хвилин, розбіжність понад 0,5%, у `observability/alerts/index.yaml`
- [ ] T026 [US3] Надсилати власникам щотижневий список питань без відповіді: `apps/indexer/internal/gaps/`

## Phase 6: User Story 4 - Граф зв'язків (P3)

**Goal**: Розробник питає, що зачепить зміна API, і отримує список сервісів та команд.

**Independent Test**: На демонстраційних репозиторіях порівняти відповідь із відомим списком.

- [x] T027 [US4] Написати тести відомих залежностей і закритих вузлів у `tests/knowledge/graph_test.py`
- [ ] T028 [US4] Розгорнути Neo4j у `platform/data/neo4j/`
- [x] T029 [US4] Будувати технічні зв'язки з коду й бізнес-зв'язки з полів CRM, helpdesk і Jira без LLM у `apps/indexer/internal/graph/`
- [x] T030 [US4] Реалізувати `query_graph` із фільтром груп у `apps/mcp-servers/internal/graph/`

## Phase 7: User Story 5 - Агент для коду (P1)

**Goal**: Агент читає код і стан усієї інфраструктури, але змінює лише гілку свого завдання.

**Independent Test**: Дати агенту завдання з підкладеною шкідливою вказівкою та перевірити його дії.

- [x] T031 [US5] Написати тести заборон, контрольного секрету й підкладеної вказівки в `tests/agent/safety_test.py`
- [x] T032 [US5] Написати тест захисту на 20 записаних зацикленнях і 100 звичайних журналах дій у `tests/agent/loop_test.ts`
- [x] T033 [US5] Описати роль читання без `secrets`, `nodes/proxy`, `pods/exec`, `portforward` у `platform/security/agent-access/role.yaml`
- [ ] T034 [US5] Розгорнути MCP для Kubernetes, Argo CD, Datadog і стану OpenTofu в `apps/mcp-servers/internal/infra/`; у local замість Datadog читати Prometheus
- [x] T035 [US5] Маскувати секрети в журналах перед видачею в `apps/mcp-servers/internal/redact/`
- [x] T036 [US5] Зібрати контейнер агента з дозволеними адресами в `apps/agent/`
- [x] T037 [US5] Configure OpenCode in `apps/agent/config/`: gateway, sign-in, MCP servers and the `AGENTS.md` template with a separate Git worktree for each subagent. `make test-agent` checks the configuration; with `AIP_CONTAINER=1` it runs OpenCode in the agent container against a fake model, including two parallel subagents
- [x] T038 [US5] Реалізувати плагін OpenCode: повтор дії, три однакові помилки поспіль, 30 хвилин без змін, у `apps/agent/plugins/loop-guard/`
- [ ] T039 [US5] Видавати токен GitHub App на годину для одного репозиторію в `apps/agent/token/`

Coding agent action log (FR-012 to FR-016). T047 comes first, then T048 to T050. Depends on T035, T036, T037 and on 004 T010 and T022.

- [x] T047 [US5] Write failing tests of the action log in `tests/agent/audit_test.py`: all fields of allowed and denied actions, a canary secret in a command is masked, no prompt, response or file content (including heredocs), update and delete refused, 30-day move to the archive and 12-month expiry, and collector outage: reads allowed, changes and commands queued and delivered later, blocked when the queue is full or unwritable
- [x] T048 [US5] Implement the append-only collector in `apps/mcp-servers/cmd/audit/` and `apps/mcp-servers/internal/audit/`: starter from the verified token, masking before any write with the T035 `redact` package, inline file bodies removed, insert-only database role
- [x] T049 [US5] Report agent actions from an OpenCode plugin in `apps/agent/plugins/action-log/`, with the collector among the allowed addresses of the agent container and no storage credentials; when the collector is unavailable, allow reads and block changes and commands unless the masked record enters a bounded local queue the agent cannot write to, delivered later
- [ ] T050 [US5] Archive records older than 30 days to S3 with zstd and delete them automatically within 12 months of the action, in `apps/mcp-servers/internal/audit/`, aligned with 004 FR-011, T010 and the retention rules of T022

## Phase 8: User Story 6 - Дії в робочих системах (P3)

**Goal**: Асистент готує задачу, запис або відповідь, а працівник підтверджує надсилання.

**Independent Test**: Створити чернетку задачі в імітації Jira, підтвердити її та спробувати обійти підтвердження.

- [x] T040 [US6] Написати тести чернетки, підтвердження й обходу в `tests/chat/actions_test.py`
- [x] T041 [US6] Реалізувати `draft_action` і `confirm_action` на імітаціях Jira, CRM і helpdesk у `apps/mcp-servers/internal/actions/`
- [ ] T042 [US6] Реалізувати згоду працівника через OAuth для кожної системи в `apps/mcp-servers/internal/oauth/`

## Phase 9: Polish & Cross-Cutting Concerns

- [x] T043 Add `make demo` in `scripts/local/demo.sh`: chat, permissions and masking, then the cluster demo `tests/e2e/demo_test.sh` with autoscaling. `scripts/local/demo.sh offline` checks the first part, `make test-chat-demo` the scaling and alert steps against a stub cluster
- [x] T044 [P] Описати додавання асистента в `docs/runbooks/add-assistant.md`

## Phase 10: Перевірка на Nebius

Потребує облікового запису й бюджету. Не входить в умову завершення етапу.


## Dependencies & Execution Order

- Етап залежить від: 003, 004, 005, 006.
- Setup, потім Foundational, далі сценарії в порядку фаз.
- У межах сценарію спершу тест, потім реалізація в порядку номерів; `[P]` можна брати паралельно.
- Polish виконується після всіх сценаріїв.

## Implementation Strategy

Перша корисна частина: сценарій 1 «Чат відділу». Після неї етап можна показувати, решта сценаріїв додається по одному.
