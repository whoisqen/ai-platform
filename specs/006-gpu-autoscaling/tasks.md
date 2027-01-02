# Tasks: Розклад і масштабування GPU

**Input**: [spec.md](./spec.md), [plan.md](./plan.md), [research.md](./research.md)

`[P]` означає, що задачу можна виконувати паралельно. `[US1]` вказує на сценарій зі spec.md. Тести пишуться першими.

## Phase 1: Setup

- [x] T001 Додати сценарії навантаження в `tests/scaling/README.md`

## Phase 2: Foundational

Блокує всі сценарії нижче.

- [x] T002 Встановити KEDA в `platform/gpu/keda/`
- [x] T003 Додати ціни пулів у `serving/prices.yaml`
- [x] T004 Перевірити, що метрики симулятора й vLLM мають однакові назви: `tests/scaling/metrics_test.py`
- [ ] T005 Описати мережеві правила сервісів етапу й перевірити дозволений і заборонений напрямок: `tests/network/scaling_test.sh`

## Phase 3: User Story 1 - Модель готова до початку дня (P1)

**Goal**: Перший сервер DeepSeek запускається о 07:00, решта денних пулів о 07:30, другий сервер DeepSeek о 09:30, щоб бути готовим до 10:00. Трафік іде лише на прогріту модель.

**Independent Test**: Прискорити годинник розкладу й перевірити, що трафік іде після прогріву.

- [x] T006 [US1] Написати тести розкладу, свят, літнього часу й заборони трафіку до прогріву в `tests/scaling/schedule_test.py`
- [x] T007 [US1] Описати робочі години й свята в `serving/schedule.yaml`
- [x] T008 [US1] Створити розклад KEDA для пулів у `serving/chart/templates/scaledobject.yaml`. While `canaryHold` is set on a release (008 T015), its minimum is one replica, also in night schedules
- [x] T009 [US1] Створити завдання прогріву кешу й контрольного запиту в `serving/warmup/`
- [x] T010 [US1] Додати алерт про неготову модель у `observability/alerts/models.yaml`
- [x] T028 [US1] Alert on a workday when DeepSeek has fewer than two ready replicas from 10:00 to 17:00, in `observability/alerts/models.yaml`

## Phase 4: User Story 2 - Нуль, пік і повернення (P1)

**Goal**: Кількість реплік зростає до появи черги й падає до нуля поза розкладом.

**Independent Test**: Подати навантаження на симулятор: 0 → N → 0 без втрачених запитів.

- [x] T011 [US2] Написати тест навантаження 0 → N → 0, роботи без Datadog і нічних запитів до закритого пулу, DeepSeek і `qwen-code` у `tests/scaling/scale_test.js`
- [x] T012 [US2] Додати правила черги, зайнятих місць, KV-кешу й поведінку без Prometheus у `serving/chart/templates/scaledobject.yaml`. While `canaryHold` is set on a release (008 T015), its minimum is one replica, also in night schedules
- [x] T013 [US2] Рахувати запити до вимкненої моделі на шлюзі в `apps/gateway/metrics.yaml`
- [ ] T014 [US2] Якщо в закритому пулі або пулі коду немає готових реплік, направляти їхні запити на `qwen-shared`; уночі ця модель є запасною й для DeepSeek; у `apps/gateway/night-routes.yaml`
- [x] T015 [US2] Задати межі: 4 репліки Qwen на пул і 4 DeepSeek у `serving/catalog/`

## Phase 5: User Story 3 - Сервери з'являються й зникають (P2)

**Goal**: Cluster Autoscaler додає сервер для нової репліки й видаляє порожній.

**Independent Test**: Створити под для KWOK і перевірити появу та видалення вузла.

- [x] T016 [US3] Write the KWOK node test in `tests/scaling/nodes_test.sh`: scale-up, fallback to a regular server and removal of empty nodes. `make test-nodes` checks the autoscaler chart (priorities, timeouts, simulated node groups, hardened pods) and runs the three scenarios against a stub cluster
- [x] T017 [US3] Install the Cluster Autoscaler with the KWOK provider for local through `clusters/local/apps/cluster-autoscaler.yaml` and `platform/gpu/cluster-autoscaler/values-local.yaml`. `make test-nodes` checks the application and the rendered chart
- [ ] T018 [US3] Підключити адаптер Nebius для prod і сертифікати взаємного TLS між ним та autoscaler у `platform/gpu/cluster-autoscaler/values-prod.yaml`
- [x] T019 [US3] Описати порядок вибору тимчасових і звичайних серверів у `platform/gpu/cluster-autoscaler/priorities.yaml`

## Phase 6: User Story 4 - Форма «Нічна зміна» (P2)

**Goal**: Відповідальний працівник обирає пули й час завершення у формі та бачить ціну.

**Independent Test**: Запустити форму від імені `gpu-operators` і перевірити вимкнення після вказаного часу.

- [x] T020 [US4] Написати тести прав і завершення зміни в `tests/scaling/night_shift_test.py`
- [ ] T021 [US4] Встановити Argo Workflows із входом через Keycloak у `platform/automation/argo-workflows/`
- [ ] T022 [US4] Створити форму з вибором пулів, часу й ціною в `platform/automation/night-shift/template.yaml`
- [ ] T023 [US4] Утримувати пули ввімкненими через под-мітку й правило KEDA в `platform/automation/night-shift/`
- [x] T024 [US4] Записувати, хто й навіщо запустив зміну, у `platform/automation/night-shift/audit.yaml`

## Phase 7: Polish & Cross-Cutting Concerns

- [x] T025 Описати ручне ввімкнення пулу в `docs/runbooks/gpu-pools.md`

## Phase 8: Перевірка на Nebius

Потребує облікового запису й бюджету. Не входить в умову завершення етапу.


## Dependencies & Execution Order

- Етап залежить від: 001, 003, 004, 005.
- Setup, потім Foundational, далі сценарії в порядку фаз.
- У межах сценарію спершу тест, потім реалізація в порядку номерів; `[P]` можна брати паралельно.
- Polish виконується після всіх сценаріїв.

## Implementation Strategy

Перша корисна частина: сценарій 1 «Модель готова до початку дня». Після неї етап можна показувати, решта сценаріїв додається по одному.
