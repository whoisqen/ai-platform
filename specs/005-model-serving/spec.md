# Feature Specification: Сервінг моделей, каталог і шлюз

**Feature Branch**: `005-model-serving`

**Created**: 2026-12-27

**Status**: Draft

**Depends on**: 002, 003, 004

**Input**: Єдина точка доступу до моделей, каталог моделей у Git, запасна модель під час збою та спільне використання GPU.

## User Scenarios & Testing

### User Story 1 - Каталог моделей у Git (Priority: P1)

Інженер додає модель одним записом у каталозі, а чарт створює решту.

**Why this priority**: Модель стає артефактом із версією, ліцензією та контрольною сумою.

**Independent Test**: Додати запис із неправильною контрольною сумою й отримати відмову.

**Acceptance Scenarios**:

1. **Given** запис відповідає схемі, **When** зміну злито, **Then** модель розгортається з указаними межами.
2. **Given** ліцензія не дозволена, **When** працює CI, **Then** злиття заблоковано.
3. **Given** контрольна сума ваг не збігається, **When** стартує под, **Then** модель не отримує трафіку.

### User Story 2 - Один шлюз до всіх моделей (Priority: P1)

Клієнт звертається до шлюзу, а той перевіряє права й обирає модель відділу.

**Why this priority**: Клієнти не залежать від того, де й яка модель працює.

**Independent Test**: Надіслати запит із токеном відділу й отримати відповідь моделі.

**Acceptance Scenarios**:

1. **Given** токен групи `support`, **When** надіслано запит, **Then** відповідає модель загального пулу.
2. **Given** токен групи `support`, **When** запитано модель закритого пулу, **Then** шлюз відповідає 403.
3. **Given** клієнт закрив з'єднання, **When** модель ще генерує, **Then** генерація зупиняється.

### User Story 3 - Чотири моделі на одній картці (Priority: P2)

Qwen, ембединги, реранкер і Whisper працюють на картці загального пулу, не заважаючи одна одній.

**Why this priority**: Окрема картка для малих моделей простоювала б.

**Independent Test**: На імітованому GPU розмістити чотири моделі й другу репліку Qwen.

**Acceptance Scenarios**:

1. **Given** одна картка поділена на чотири частки, **When** стартують чотири моделі, **Then** усі поди отримують GPU.
2. **Given** одна репліка Qwen уже працює, **When** додається друга, **Then** вона не стає на ту саму картку.
3. **Given** запис каталогу перевищує пам'ять картки, **When** працює CI, **Then** злиття заблоковано.

### User Story 4 - Запасна модель і кеш розмов (Priority: P2)

Під час збою відповідає запасна модель, а звичайна розмова повертається до своєї репліки.

**Why this priority**: Користувач отримує відповідь, а довгий контекст не обчислюється знову.

**Independent Test**: Зупинити основну модель під час розмови й отримати відповідь запасної.

**Acceptance Scenarios**:

1. **Given** DeepSeek недоступний, **When** надійшов запит, **Then** відповідає Qwen, у відповіді вказано назву моделі.
2. **Given** розмова має кілька повідомлень, **When** надходить наступне, **Then** воно потрапляє на ту саму репліку.
3. **Given** два відділи надіслали однаковий початок, **When** перевіряється кеш, **Then** кеш одного відділу не використано для іншого.
4. **Given** один відділ надіслав 100 запитів, **When** інший надсилає один, **Then** він не чекає завершення всіх 100.

### Edge Cases

- Усі репліки зайняті: запит стає у справедливу чергу між відділами.
- Розмова довша за вікно запасної моделі: клієнт стискає історію й повторює запит.
- Модель повторює ту саму фразу: генерація зупиняється з поясненням.
- Частка GPU не ізолює пам'ять: кожна модель має явну межу.

## Requirements

### Functional Requirements

- **FR-001**: Кожен запит до моделі МАЄ проходити через шлюз.
- **FR-002**: Шлюз МАЄ перевіряти токен і групу.
- **FR-003**: Модель МАЄ описуватися записом каталогу з версією, ліцензією та контрольною сумою.
- **FR-004**: Модель НЕ МАЄ отримувати трафік до перевірки ваг і контрольного запиту.
- **FR-005**: Кеш МАЄ бути розділений між відділами.
- **FR-006**: Під час збою МАЄ відповідати запасна модель.
- **FR-007**: Кількість запитів працівника НЕ МАЄ обмежуватися квотою.
- **FR-008**: Назва моделі, яка відповіла, МАЄ бути видимою.
- **FR-009**: Запити МАЮТЬ чекати у справедливій черзі між відділами.
- **FR-010**: Каталог МАЄ задавати вікно, резерв на відповідь, формат кешу й ліміти вхідних файлів.

### Key Entities

- **Запис каталогу**: модель, версія, ваги, межі контексту й пам'яті, пул, запасна модель.
- **Маршрут**: група, модель, запасна модель, ключ кешу.

## Success Criteria

### Measurable Outcomes

Етап завершено, коли виконано перші дві групи. Група Nebius перевіряється окремою задачею після появи облікового запису.

**Local**

- **SC-001**: Чат відповідає через шлюз малою моделлю.
- **SC-002**: При зупинці моделі запасна відповідає до 5 секунд.
- **SC-003**: Чотири моделі ділять одну імітовану картку.
- **SC-004**: 115 одночасних запитів до симулятора проходять без помилок.

**Код prod без хмари**

- **SC-005**: Маніфести vLLM проходять перевірку схем.
- **SC-006**: Сума пам'яті моделей не перевищує 90 ГіБ на картку.

**Nebius**

- **SC-007**: Якість не нижча за 90% від Claude Sonnet на 100 задачах.
- **SC-008**: 115 одночасних генерацій у межах SLO.
- **SC-009**: Модель знаходить 95% схованих фактів на 100, 200 і 400 тисячах токенів.
- **SC-010**: Перший токен у чаті до 1,5 секунди для 95% запитів.

**Заміри**

- **SC-011**: Звіт показує, як пакетна обробка, кеш префікса, довжина контексту й квантизація змінюють швидкість і ціну мільйона токенів на одній картці.

## Assumptions

- У local працює мала Qwen на процесорі, тому якість і швидкість там не оцінюються.
- Симулятор віддає ті самі метрики, що vLLM.

## Amendment 2026-12-30: model routes, reasoning mode and semantic cache

Where this amendment differs from the text above, the amendment applies.

### Model routes

| Route | Model | Mode |
| --- | --- | --- |
| `code` | DeepSeek V4.1 Flash (checkpoint `DeepSeek-V4.1-Flash-1214`, MIT) | Thinking on (`thinking: true`), effort `high` by default, `low` for agent service steps, `xhigh` on request; set on every request |
| `reasoning` | The same DeepSeek V4.1 Flash deployment | Reasoning (`thinking: true`), set on every request |
| `general` | Qwen4-35B-A3B | Set on every request; thinking on for requests that ask for reasoning |

DeepSeek serves only the `developers` group, on both `code` and `reasoning`; the gateway rejects other groups by the group claim of the token. Other employees get reasoning from the thinking mode of Qwen4-35B-A3B on `general`.

There is no separate reasoning model. A route does not widen access: the department's group still selects the pool, and a request for a closed-pool model from a group without that right is still refused with 403.

### User Story 5 - Three routes, reasoning switched per request (Priority: P2)

A client chooses `code`, `reasoning` or `general`, and the gateway selects the model and the mode.

**Independent Test**: Send a request to each route and check the model and the mode that reached the backend.

**Acceptance Scenarios**:

1. **Given** a request to any DeepSeek route, **When** the gateway forwards it, **Then** the thinking mode is set explicitly in the request, whatever the client sent.
2. **Given** several DeepSeek replicas run, **When** requests of either mode arrive, **Then** any replica serves them; all replicas are identical.
3. **Given** a request on `reasoning`, **When** it reaches a replica, **Then** thinking is on with effort `max`; on `code` it is on with effort `high` by default, `low` or `xhigh` when the request asks for it, and never `max`.
4. **Given** one DeepSeek replica is unavailable, **When** requests of both modes arrive, **Then** the remaining replicas serve them.
5. **Given** each model has its own minimum and maximum replica count, **When** one model scales, **Then** the other models' replica counts do not change.
6. **Given** a token without the `developers` group, **When** it calls `code` or `reasoning`, **Then** the gateway answers 403.
7. **Given** an employee outside `developers` asks for reasoning on `general`, **When** the request reaches Qwen, **Then** thinking is on.
8. **Given** DeepSeek is unavailable, **When** a developer sends a request, **Then** Qwen answers with the same thinking setting and its name in the response; an unavailable Qwen is never replaced by DeepSeek.
9. **Given** the limit of concurrent reasoning requests is reached, **When** another one arrives, **Then** it waits in the queue.
10. **Given** `code` and other requests wait, **When** capacity frees up, **Then** `code` requests are served first.

### User Story 6 - Narrow semantic cache for repeated general questions (Priority: P3)

A repeated general question on `general` is answered from the cache of the same department.

**Independent Test**: Ask a paraphrased question twice from one department and once from another.

**Acceptance Scenarios**:

1. **Given** an eligible answer is cached, **When** the same department asks a sufficiently similar question, **Then** the cached answer is returned.
2. **Given** the same question from another department, **When** the cache is checked, **Then** the entry is not used.
3. **Given** a request on `code` or `reasoning`, or with agent tool calls, or whose answer uses access-restricted documents or personal data, **When** it is processed, **Then** the cache is neither read nor written.
4. **Given** the document index is rebuilt or the entry's TTL expires, **When** the question is repeated, **Then** the model answers again.
5. **Given** the measurement report is missing or misses its thresholds, **When** the platform is deployed, **Then** the semantic cache stays disabled.

### Edge Cases

- Eligibility cannot be established: the request bypasses the cache.

### Functional Requirements

- **FR-011**: The gateway MUST expose the routes `code`, `reasoning` and `general`.
- **FR-012**: The gateway MUST set the DeepSeek thinking mode explicitly on every request.
- **FR-013**: DeepSeek replicas MUST be identical; the reasoning mode MUST NOT determine which replica can serve a request.
- **FR-014**: Each model MUST have its own minimum and maximum replica count.
- **FR-019**: DeepSeek MUST serve only the `developers` group, decided by the token group claim.
- **FR-020**: Other groups MUST get reasoning from Qwen4-35B-A3B with thinking on.
- **FR-021**: Fallback between DeepSeek and Qwen MUST be one-way, from DeepSeek to Qwen, and only for developers' requests.
- **FR-022**: The gateway MUST limit concurrent reasoning requests and reasoning length, and MUST give `code` requests higher queue priority.
- **FR-015**: The semantic cache MUST apply only to repeated general questions on `general`, and MUST bypass any request whose eligibility is unknown.
- **FR-016**: The semantic cache MUST NOT serve `code`, `reasoning`, agent tool calls, or answers that use access-restricted documents or personal data.
- **FR-017**: Semantic cache entries MUST be separated by department, expire by TTL and be invalidated on reindex.
- **FR-018**: The semantic cache MUST use a high similarity threshold and MUST stay disabled until hit rate, saved tokens and false hits on a test set are measured.

### Success Criteria

**Local**

- **SC-012**: All three routes answer through the gateway, and 100% of DeepSeek route requests carry an explicit mode.
- **SC-013**: With one replica stopped, requests of both modes are served by the remaining one.
- **SC-014**: Excluded and cross-department requests produce zero semantic cache hits.

**Measurements**

- **SC-015**: A report states hit rate, saved tokens and false hits on the test set. The acceptance thresholds are set before the measurement.
