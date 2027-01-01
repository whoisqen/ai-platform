# Tasks: Сервінг моделей, каталог і шлюз

**Input**: [spec.md](./spec.md), [plan.md](./plan.md), [research.md](./research.md), [model-catalog.md](./contracts/model-catalog.md)

`[P]` означає, що задачу можна виконувати паралельно. `[US1]` вказує на сценарій зі spec.md. Тести пишуться першими.

## Phase 1: Setup

- [x] T001 Створити каталоги `apps/gateway/` і `serving/` із описом у `serving/README.md`

## Phase 2: Foundational

Блокує всі сценарії нижче.

- [x] T002 Додати fake-gpu-operator у `platform/gpu/fake-gpu/`
- [ ] T003 Описати мережеві правила сервісів етапу й перевірити дозволений і заборонений напрямок: `tests/network/serving_test.sh`

## Phase 3: User Story 1 - Каталог моделей у Git (P1)

**Goal**: Інженер додає модель одним записом у каталозі, а чарт створює решту.

**Independent Test**: Додати запис із неправильною контрольною сумою й отримати відмову.

- [x] T004 [US1] Створити схему за `contracts/model-catalog.md`, приклади помилок і перевірку параметрів vLLM на рендері чарту в `serving/catalog/schema.json` і `serving/catalog/tests/`
- [x] T005 [US1] Створити чарт для vLLM, llama.cpp і симулятора в `serving/chart/`
- [x] T006 [US1] Завантажувати ваги окремим завданням, звіряти суми файлів і ставити позначку версії, яку перевіряє под, у `serving/weights/`
- [x] T007 [US1] Задати формат KV-кешу, вікно, резерв, ліміти зображень, відео й аудіо та спекулятивну генерацію в `serving/catalog/` і `serving/chart/`; винесення в RAM вимкнене
- [ ] T008 [US1] Додати записи моделей у `serving/catalog/prod/` і `serving/catalog/local/`, зокрема симулятора, і набори `clusters/{local,local-lite,ci}/`
- [x] T009 [P] [US1] Перевіряти ліцензію та схему в `.github/workflows/models.yml`

## Phase 4: User Story 2 - Один шлюз до всіх моделей (P1)

**Goal**: Клієнт звертається до шлюзу, а той перевіряє права й обирає модель відділу.

**Independent Test**: Надіслати запит із токеном відділу й отримати відповідь моделі.

- [ ] T010 [US2] Написати тести прав, вибору моделі, скасування й заборони прямого звернення до моделі в `tests/gateway/routing_test.py`
- [x] T011 [US2] Перевірити в Agent Router чергу за відділом і `cache_salt`, записати в `research.md`, розгорнути дві репліки в `apps/gateway/`
- [x] T012 [US2] Перевіряти токен і групи на шлюзі: `apps/gateway/auth.yaml`
- [x] T013 [US2] Налаштувати маршрути відділів у `apps/gateway/routes.yaml`
- [x] T014 [US2] Встановити ліміт запиту 200 МБ і час очікування для довгих відповідей у `apps/gateway/limits.yaml`

## Phase 5: User Story 3 - Чотири моделі на одній картці (P2)

**Goal**: Qwen, ембединги, реранкер і Whisper працюють на картці загального пулу, не заважаючи одна одній.

**Independent Test**: На імітованому GPU розмістити чотири моделі й другу репліку Qwen.

- [x] T015 [US3] Написати тест розміщення на fake-gpu-operator у `tests/serving/gpu_sharing_test.sh`
- [x] T016 [US3] Описати NVIDIA GPU Operator із драйверами від Talos і time-slicing загального пулу в `platform/gpu/gpu-operator/`
- [x] T017 [US3] Заборонити дві репліки Qwen на одній картці в `serving/chart/templates/deployment.yaml`
- [x] T018 [US3] Перевіряти суму пам'яті моделей у `scripts/checks/gpu-budget.py`

## Phase 6: User Story 4 - Запасна модель і кеш розмов (P2)

**Goal**: Під час збою відповідає запасна модель, а звичайна розмова повертається до своєї репліки.

**Independent Test**: Зупинити основну модель під час розмови й отримати відповідь запасної.

- [ ] T019 [US4] Написати тести запасної моделі, закріплення розмови, поділу кешу, справедливої черги та 115 одночасних запитів у `tests/gateway/fallback_test.py`
- [x] T020 [US4] Налаштувати запасні моделі в `apps/gateway/fallback.yaml`
- [ ] T021 [US4] Налаштувати справедливу чергу між відділами й пріоритет чату при збої картки в `apps/gateway/queue.yaml`
- [x] T022 [US4] Закріплювати розмову за реплікою в `apps/gateway/affinity.yaml`
- [ ] T023 [US4] Додавати ключ кешу відділу на шлюзі в `apps/gateway/cache-salt.yaml`
- [x] T024 [US4] Додати метрики кешу, цілі 80% для агента й 40% для чату та алерт у `observability/alerts/cache.yaml`
- [x] T025 [US4] Описати порядок промпту: незмінна частина спочатку, дата й ім'я в кінці, у `serving/prompt-order.md`
- [x] T026 [US4] Завершувати поточні запити перед зупинкою репліки в `serving/chart/templates/deployment.yaml`
- [x] T027 [US4] Увімкнути виявлення повторів і межу міркувань у `serving/catalog/`

## Phase 7: Polish & Cross-Cutting Concerns

- [x] T028 Описати додавання моделі в `docs/runbooks/add-model.md`
- [ ] T029 Оновити виміри пам'яті й диска в `docs/local-resources.md`

## Phase 8: Перевірка на Nebius

Потребує облікового запису й бюджету. Не входить в умову завершення етапу.

- [ ] T030 Перевірити якість на 100 задачах: `docs/verification/model-quality.md`
- [ ] T031 Перевірити навантаження й довгий контекст: `docs/verification/model-performance.md`
- [ ] T032 Перевірити пам'ять чотирьох моделей на реальній картці: `docs/verification/gpu-sharing.md`

## Phase 9: Заміри продуктивності на безкоштовному GPU

Залежить від T005. Запуск у Colab (T4, 16 ГБ) робить людина зі свого облікового запису, без тунелів і зовнішнього доступу.

- [x] T033 Написати перевірку формату результатів і розрахунку ціни мільйона токенів у `serving/bench/tests/report_test.py`
- [x] T034 Описати матрицю замірів (пакетна обробка, кеш префікса, довжина контексту, квантизація) і звіт поверх готового `vllm bench serve` у `serving/bench/`
- [x] T035 Підготувати ноутбук запуску матриці з малою Qwen у `serving/bench/colab.ipynb`
- [ ] T036 Записати виміряні TTFT, токени за секунду, пам'ять GPU, ціну й висновки в `docs/verification/performance-colab.md`
- [x] T037 [US3] Set the node label `nvidia.com/device-plugin.config: shared` on the general GPU pool in `talos/prod/`, so that time-slicing applies

## Phase 10: User Story 5 - Three routes, reasoning switched per request (P2)

**Goal**: A client chooses `code`, `reasoning` or `general`, and the gateway selects the model and the mode.

**Independent Test**: Send a request to each route and check the model and the mode that reached the backend.

- [x] T038 [US5] Write tests of the three routes, the explicit mode on every DeepSeek request and both modes served by any replica, the `developers`-only rule, one-way fallback, reasoning limits and `code` priority in `tests/gateway/reasoning_mode_test.py`
- [x] T039 [US5] Set separate min/max replicas per model in `serving/catalog/`
- [ ] T040 [US5] Verify `chat_template_kwargs` and `reasoning_effort` on vLLM 0.31.0 or later with `DeepSeek-V4.1-Flash-1214`, and request body rewriting in Agent Router; record in `research.md`
- [ ] T041 [US5] Configure the `code`, `reasoning` and `general` routes and set thinking per request (`code` on: effort `high` by default, `low` for agent service steps, `xhigh` when the agent asks for it; `reasoning` on with effort `max`; `general` as requested; `code` thinking is never switched off) in `apps/gateway/routes.yaml`
- [x] T043 [US5] Reconcile the DeepSeek pool platform, region and price with 8 x H200 (`eu-north1` or `eu-west1`, as in `infra/envs`) in `serving/prices.yaml` and `research.md`
- [ ] T050 [US5] Verify the thinking mode of Qwen4-35B-A3B on the pinned vLLM version and how a request switches it; record in `research.md`
- [x] T051 [US5] Allow DeepSeek only to the `developers` token group in `apps/gateway/auth.yaml`
- [x] T052 [US5] Make fallback one-way, DeepSeek to Qwen for developers, in `apps/gateway/fallback.yaml`
- [ ] T053 [US5] Limit concurrent reasoning requests and reasoning length in `apps/gateway/limits.yaml`, and give `code` higher queue priority in `apps/gateway/queue.yaml`

## Phase 11: User Story 6 - Narrow semantic cache (P3)

**Goal**: A repeated general question on `general` is answered from the cache of the same department.

**Independent Test**: Ask a paraphrased question twice from one department and once from another.

- [x] T044 [US6] Evaluate vLLM Semantic Router, including compatibility with Agent Router, separation, exclusions, TTL and invalidation; record the decision in `research.md`
- [x] T045 [P] [US6] Build a false-hit test set of similar questions with different correct answers in `tests/quality/sets/semantic-cache.jsonl`, and set the acceptance thresholds
- [x] T046 [US6] Write tests of exclusions, department separation, TTL, invalidation on reindex and the disabled default in `tests/gateway/semantic_cache_test.py`
- [ ] T047 [US6] Add the semantic cache, disabled by default, in `apps/gateway/semantic-cache.yaml`, and list the file in `docs/structure.md`
- [ ] T048 [US6] Invalidate semantic cache entries when the document index is rebuilt, in `apps/gateway/semantic-cache.yaml`
- [ ] T049 [US6] Measure hit rate, saved tokens and false hits and record the enabling decision in `docs/verification/semantic-cache.md`

## Dependencies & Execution Order

- Етап залежить від: 002, 003, 004.
- Setup, потім Foundational, далі сценарії в порядку фаз.
- У межах сценарію спершу тест, потім реалізація в порядку номерів; `[P]` можна брати паралельно.
- Polish виконується після всіх сценаріїв.

## Implementation Strategy

Перша корисна частина: сценарій 1 «Каталог моделей у Git». Після неї етап можна показувати, решта сценаріїв додається по одному.

Dependencies of User Stories 5 and 6 (amendment 2026-12-30):

- T038 depends on T010. T040 depends on T011. T039 depends on T008 and T040.
- T050 has no dependencies. T051 depends on T012 and T038. T052 depends on T020 and T038. T053 depends on T014, T021, T038 and T041.
- T041 depends on T012, T013, T038, T040 and T050. T043 has no dependencies. T042 is withdrawn: replicas are not split by mode.
- T044 has no dependencies. T046 depends on T044 and T045.
- T047 depends on T012, T041 and T046. T048 depends on T047 and on the reindex event of the stage 007 indexer.
- T049 depends on T045, T047 and T048. The cache is enabled only after T049.
- T047 also defines the request mark that makes a question eligible for the cache. T049 depends on the stage 007 chat (`apps/librechat/`) sending that mark; without it every request bypasses the cache.
