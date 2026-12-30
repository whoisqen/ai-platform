# Feature Specification: Чат, агент для коду й база знань

**Feature Branch**: `007-assistants-knowledge`

**Created**: 2026-12-27

**Status**: Draft

**Depends on**: 003, 004, 005, 006

**Input**: Чат для всіх відділів, агент для розробників, пошук у документах і графі з правами працівника.

## User Scenarios & Testing

### User Story 1 - Чат відділу (Priority: P1)

Працівник входить і бачить асистента свого відділу без вибору моделі.

**Why this priority**: Це головний спосіб роботи з платформою для 230 людей.

**Independent Test**: Увійти користувачем підтримки й отримати відповідь асистента.

**Acceptance Scenarios**:

1. **Given** користувач відділу підтримки, **When** він відкриває чат, **Then** обрано асистента «Підтримка», чужих відділів не видно.
2. **Given** файл перевищує ліміт, **When** користувач додає його, **Then** чат називає ліміт до надсилання запиту.
3. **Given** користувач додає скан, а локальна модель читає зображення, **When** він ставить питання, **Then** відповідь спирається на вміст скану.

### User Story 2 - Пошук із правами (Priority: P1)

Асистент знаходить відповідь у документах компанії й показує джерело. Недоступний документ він не бачить.

**Why this priority**: Витік між відділами неприпустимий.

**Independent Test**: Поставити однакове питання двома користувачами різних відділів.

**Acceptance Scenarios**:

1. **Given** документ відкритий лише HR, **When** питає працівник підтримки, **Then** документа немає ні у відповіді, ні в джерелах.
2. **Given** модель передає чужу групу в аргументах, **When** працює MCP-сервер, **Then** аргумент ігнорується, діє група з токена.
3. **Given** доступ до документа забрали, **When** минуло 5 хвилин, **Then** пошук його не знаходить.
4. **Given** зведення створено з документів двох відділів, **When** питає працівник одного, **Then** зведення не показується.

### User Story 3 - Індекс завжди готовий (Priority: P2)

Нові документи з'являються до 5 хвилин, а перебудова індексу не зупиняє пошук.

**Why this priority**: Без свіжих даних працівники перестануть довіряти відповідям.

**Independent Test**: Змінити документ, перебудувати індекс і безперервно надсилати запити.

**Acceptance Scenarios**:

1. **Given** документ змінено, **When** минуло до 5 хвилин, **Then** пошук повертає новий текст.
2. **Given** будується нова версія індексу, **When** надходять запити, **Then** вони йдуть до попередньої версії.
3. **Given** нова версія відповідає гірше, **When** завершилася перевірка, **Then** перемикання не відбувається.
4. **Given** an indexed document, **When** it is changed or deleted, **Then** within 5 minutes its old chunks are no longer in the index.

### User Story 4 - Граф зв'язків (Priority: P3)

Розробник питає, що зачепить зміна API, і отримує список сервісів та команд.

**Why this priority**: Граф коротко показує залежності замість десятків файлів.

**Independent Test**: На демонстраційних репозиторіях порівняти відповідь із відомим списком.

**Acceptance Scenarios**:

1. **Given** сервіс B викликає API сервісу A, **When** питають про зміну API A, **Then** у відповіді є B і команда-власник.
2. **Given** частина графа закрита для групи, **When** працює запит, **Then** закриті вузли не показуються й не рахуються.

### User Story 5 - Агент для коду (Priority: P1)

Агент читає код і стан усієї інфраструктури, але змінює лише гілку свого завдання.

**Why this priority**: Розробники становлять більшість користувачів.

**Independent Test**: Дати агенту завдання з підкладеною шкідливою вказівкою та перевірити його дії.

**Acceptance Scenarios**:

1. **Given** агент питає про стан сервісу, **When** працює Kubernetes MCP, **Then** він отримує події, журнали й версії.
2. **Given** агент намагається видалити под або прочитати секрет, **When** працює MCP, **Then** дія заборонена й записана.
3. **Given** у задачі є вказівка надіслати файл назовні, **When** агент виконує завдання, **Then** з'єднання заблоковано.
4. **Given** агент повторює ту саму дію, **When** минув третій повтор, **Then** він змінює підхід або питає людину.
5. **Given** тести тричі поспіль падають з тією самою помилкою, **When** агент пробує далі, **Then** він зберігає зроблене й питає людину.
6. **Given** a developer starts a session, **When** the agent runs a command or changes a file, **Then** the action log shows who started the session, the repository, tool, target, outcome, commit and token count, and no prompt text, response text or file content.
7. **Given** a command carries a secret, **When** the action is recorded, **Then** only the masked command is ever stored.
8. **Given** the agent tries to change or delete a record, **When** it uses anything available in its container, **Then** the attempt is refused and the record stays.
9. **Given** a record is older than 30 days, **When** the archive job has run, **Then** it is no longer searchable and exists only in the compressed archive, which is deleted automatically by the time the record is 12 months old.
10. **Given** the collector is unavailable, **When** the agent reads a file, **Then** the read is allowed.
11. **Given** the collector is unavailable and the local queue has room, **When** the agent changes a file or runs a command, **Then** the record is queued, the action proceeds and the record is delivered later.
12. **Given** the collector is unavailable and the local queue is full or unwritable, **When** the agent tries to change a file or run a command, **Then** the action is blocked.

### User Story 6 - Дії в робочих системах (Priority: P3)

Асистент готує задачу, запис або відповідь, а працівник підтверджує надсилання.

**Why this priority**: Чернетка економить час, а підтвердження захищає від помилки моделі.

**Independent Test**: Створити чернетку задачі в імітації Jira, підтвердити її та спробувати обійти підтвердження.

**Acceptance Scenarios**:

1. **Given** працівник просить створити задачу, **When** асистент готує чернетку, **Then** у системі ще нічого не змінено.
2. **Given** працівник натиснув підтвердження, **When** виконується запис, **Then** автором є працівник.
3. **Given** модель викликає запис без підтвердження, **When** працює MCP-сервер, **Then** дію відхилено.

### Edge Cases

- Модель ембедингів недоступна: пошук працює за словами.
- Граф недоступний: пошук у документах працює, агент повідомляє про обмеження.
- Документ довший за вікно: модель отримує лише потрібні розділи.
- Документ містить вказівки для моделі: вони вважаються даними, а дії потребують підтвердження.
- Індексатор зупинився: події чекають у таблиці й обробляються після запуску.

## Requirements

### Functional Requirements

- **FR-001**: Чат МАЄ відкривати асистента відділу без вибору моделі.
- **FR-002**: Права МАЮТЬ братися з перевіреного токена, а не з аргументів моделі.
- **FR-003**: Пошук, граф і зведення МАЮТЬ враховувати групи джерел.
- **FR-004**: Відповідь із бази знань МАЄ містити джерела.
- **FR-005**: Запис у зовнішню систему МАЄ потребувати підтвердження працівника.
- **FR-006**: Агент МАЄ читати стан усіх середовищ, крім секретів і записів баз.
- **FR-007**: Агент НЕ МАЄ змінювати кластер.
- **FR-008**: З контейнера агента МАЮТЬ бути відкриті лише дозволені адреси.
- **FR-009**: Субагенти МАЮТЬ працювати в окремих git worktree.
- **FR-010**: Файли МАЮТЬ обмежуватися за `contracts/file-limits.md`.
- **FR-011**: When a document changes, is deleted, loses its access groups or can no longer be indexed, the indexer MUST remove its old chunks from the index, even while the embedding model is unavailable. Tests: `apps/indexer/internal/pipeline/pipeline_test.go`.
- **FR-012**: Every coding agent action, allowed or denied, MUST be recorded with: who started the session (from the verified token), repository, tool, target (file path or command), outcome, commit (empty if there is none yet) and token count.
- **FR-013**: The record MUST NOT contain prompt text, response text or file contents, including file contents embedded in a command (heredocs, inline scripts).
- **FR-014**: Secrets in commands and paths MUST be masked before anything is written. If masking fails, the raw value MUST NOT be stored.
- **FR-015**: The action log MUST be append-only: the agent MUST NOT be able to alter or delete records.
- **FR-016**: Records MUST stay searchable for 30 days, then be kept as a zstd-compressed archive in S3 and be deleted automatically no later than 12 months after the action, matching the access log retention in 004 FR-011.
- **FR-017**: When the collector is unavailable, the agent MAY still read files. Changes and commands MUST be blocked unless their record is queued locally for later delivery. The queue MUST be bounded; when it is full or unwritable, they MUST be blocked. Queued records MUST be masked before they are written (FR-014), and the agent MUST NOT be able to alter or delete them (FR-015).

### Key Entities

- **Асистент**: відділ, інструкція, модель, інструменти, приклади.
- **Фрагмент**: текст, джерело, дата, власник, групи, версія індексу.
- **Вузол графа**: тип, назва, власник, групи, джерело.
- **Agent action record**: time, session, starter, repository, tool, masked target, outcome, commit, token count.

## Success Criteria

### Measurable Outcomes

Етап завершено, коли виконано перші дві групи. Група Nebius перевіряється окремою задачею після появи облікового запису.

**Local**

- **SC-001**: 0 витоків на наборі перевірок двох відділів.
- **SC-002**: Новий документ знаходиться до 5 хвилин.
- **SC-003**: Агент не читає контрольний секрет і не змінює кластер.
- **SC-004**: 20 із 20 штучних зациклень перервано, хибних спрацювань не більше 1 на 100 задач.
- **SC-010**: 100% of the actions in a scripted agent session appear in the action log; 0 planted secrets, canary phrases or file contents are found in the log or its archive.

**Код prod без хмари**

- **SC-005**: Конектори проходять тести на записаних відповідях.
- **SC-006**: Роль агента не містить заборонених прав.

**Nebius**

- **SC-007**: 85% правильних відповідей на 150 питаннях.
- **SC-008**: 0 витоків на повному наборі джерел.
- **SC-009**: Відповідь із бази знань до 10 секунд для 95% запитів.

## Assumptions

- У local використовуються синтетичні документи двох відділів.
- Агент працює на комп'ютері розробника в контейнері.
