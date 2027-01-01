# Tasks: Випуск моделей: тести, canary і відкат

**Input**: [spec.md](./spec.md), [plan.md](./plan.md), [research.md](./research.md)

`[P]` означає, що задачу можна виконувати паралельно. `[US1]` вказує на сценарій зі spec.md. Тести пишуться першими.

## Phase 1: Setup

- [x] T001 Додати дві версії симулятора в `serving/catalog/local/`

## Phase 2: Foundational

Блокує всі сценарії нижче.

- [x] T002 Описати єдиний формат результату тестів у `tests/quality/result.schema.json`
- [ ] T003 Описати мережеві правила сервісів етапу й перевірити дозволений і заборонений напрямок: `tests/network/release_test.sh`

## Phase 3: User Story 1 - Погіршення не проходить (P1)

**Goal**: Інженер відкриває pull request із новою моделлю чи промптом і отримує порівняння з поточною версією.

**Independent Test**: Запропонувати навмисно погіршену версію й отримати відмову.

- [x] T004 [US1] Додати погіршені версії моделі, промпту й пошуку із заданими відповідями в `tests/release/fixtures/`
- [x] T005 [US1] Описати набори питань (щонайменше 20 у кожному) і правила оцінки в `tests/quality/`
- [ ] T006 [US1] Створити завдання якості й швидкості, що проганяє набори знань через пошук і викликає суддю, в `platform/automation/model-tests/workflow.yaml`
- [x] T007 [US1] Порівнювати результат із поточною версією в `scripts/models/compare.py`
- [ ] T008 [US1] Додавати звіт у pull request через `.github/workflows/models.yml`
- [x] T023 [US1] Додати межу 5 пунктів на набір, оцінку пошуку й версії судді та його промпту в `tests/quality/result.schema.json` і `scripts/models/compare.py`; результати різних суддів не порівнюються
- [x] T024 [US1] Написати промпт і рубрику судді, імітованого суддю й тести в `tests/quality/judge.py`
- [x] T025 [US1] Перевіряти, чи знайдено очікуваний документ (`source` з `images/demo-data/questions/questions.json`), у `tests/quality/retrieval.py`
- [ ] T026 [US1] Перевірити обрану модель судді (Gemma 4 31B) калібруванням на 50 відповідях і записати результат у `docs/verification/judge-calibration.md`
- [x] T027 [US1] Написати тест перевірки до злиття (без схвалення, новий коміт, форк, немає GPU) у `tests/release/premerge_test.py`
- [ ] T028 [US1] Створити завдання перевірки кандидата після схвалення коміту, що повертає статус у pull request, у `platform/automation/model-tests/premerge.yaml`

## Phase 4: User Story 2 - Canary і повний перехід (P1)

**Goal**: Нова версія отримує 10% трафіку на робочий день, потім увесь.

**Independent Test**: Запустити дві версії симулятора й порахувати розподіл трафіку.

- [x] T009 [US2] Написати тест розподілу й закріплення розмови в `tests/release/canary_test.py`
- [ ] T010 [US2] Обирати версію випуску за хешем ідентифікатора розмови; те саме правило використовують шлюз для моделі, LibreChat для промпту й MCP-сервер для індексу: `apps/gateway/canary.yaml`, `apps/mcp-servers/internal/release/`
- [ ] T011 [US2] Створити процес canary: спершу набір перевірок на новій версії з часткою 0, далі перевірка метрик, у `platform/automation/model-release/workflow.yaml`. The new version is a separate release under another `name`; set `canaryHold: true` on the previous release before canary starts and remove it when canary ends
- [x] T012 [US2] Збільшувати частку через pull request в окремому застосунку Argo CD `model-canary`: `scripts/models/promote.sh`

## Phase 5: User Story 3 - Швидкий відкат (P1)

**Goal**: Якщо показники падають, трафік повертається на попередню версію.

**Independent Test**: Увімкнути помилки в новій версії симулятора під час canary.

- [x] T013 [US3] Написати тест автоматичного відкату й перевірити, що сторонній коміт після нього не повертає частку, у `tests/release/rollback_test.py`
- [ ] T014 [US3] Якщо показники порушено: вимкнути автосинхронізацію лише `model-canary`, поставити частку 0, відкрити pull request із тим самим значенням, після злиття ввімкнути синхронізацію, у `platform/automation/model-release/rollback.yaml`; кореневий застосунок ігнорує `spec.syncPolicy` лише для `model-canary`. Keep `canaryHold` on the previous release until the rollback is complete, then remove it in the same pull request
- [x] T015 [US3] Тримати попередню репліку до завершення canary в `serving/chart/`
- [x] T016 [US3] Описати відкат моделі в `docs/runbooks/model-rollback.md`

## Phase 6: User Story 4 - Відповідь можна пояснити (P2)

**Goal**: Для скарги видно модель, промпт і версію індексу, які дали відповідь.

**Independent Test**: Знайти запис відповіді й перевірити три версії.

- [x] T017 [US4] Написати тест трьох версій і оцінки працівника в `tests/release/trace_test.py`
- [ ] T018 [US4] Записувати версії моделі, промпту й індексу в Langfuse: `apps/gateway/tracing.yaml`
- [ ] T019 [US4] Передавати оцінку «погано» з LibreChat у Langfuse: `apps/librechat/feedback/`
- [x] T020 [US4] Описати додавання питання до набору в `docs/runbooks/quality-feedback.md`

## Phase 7: Polish & Cross-Cutting Concerns

- [ ] T021 Описати повний шлях випуску моделі в `docs/model-release.md`

## Phase 8: Перевірка на Nebius

Потребує облікового запису й бюджету. Не входить в умову завершення етапу.

- [ ] T022 Випустити нову версію Qwen через canary: `docs/verification/model-release.md`

## Dependencies & Execution Order

- Етап залежить від: 005, 006, 007.
- Setup, потім Foundational, далі сценарії в порядку фаз.
- У межах сценарію спершу тест, потім реалізація в порядку номерів; `[P]` можна брати паралельно.
- Polish виконується після всіх сценаріїв.

## Implementation Strategy

Перша корисна частина: сценарій 1 «Погіршення не проходить». Після неї етап можна показувати, решта сценаріїв додається по одному.
