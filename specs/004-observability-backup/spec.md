# Feature Specification: Моніторинг, алерти й резервні копії

**Feature Branch**: `004-observability-backup`

**Created**: 2026-12-27

**Status**: Draft

**Depends on**: 002, 003

**Input**: Команда бачить стан платформи, отримує алерти з інструкцією та вміє відновити дані з копії.

## User Scenarios & Testing

### User Story 1 - Стан платформи видно (Priority: P1)

Черговий відкриває одну панель і бачить доступність, затримки, GPU та черги.

**Why this priority**: Без метрик неможливо масштабувати моделі й перевіряти релізи.

**Independent Test**: Надіслати тестове навантаження й побачити його на панелі.

**Acceptance Scenarios**:

1. **Given** сервіс отримує запити, **When** черговий відкриває панель, **Then** видно частку помилок, затримку й чергу.
2. **Given** тестовий сервіс отримав контрольну фразу, **When** перевіряються журнали й метрики, **Then** фрази там немає.

### User Story 2 - Алерт веде до дії (Priority: P1)

Черговий отримує лише алерти, які потребують дії, і в кожному є посилання на інструкцію.

**Why this priority**: Зайві алерти привчають їх ігнорувати.

**Independent Test**: Зупинити сервіс і перевірити, що надійшов один алерт із посиланням.

**Acceptance Scenarios**:

1. **Given** сервіс недоступний понад 10 хвилин у робочий час, **When** працює правило, **Then** надходить один алерт із посиланням на інструкцію.
2. **Given** збій стався вночі, **When** GPU при цьому не простоює, **Then** створюється задача на ранок, а черговий не прокидається.
3. **Given** сервіс відновився, **When** минуло 5 хвилин, **Then** алерт закривається.

### User Story 3 - Дані відновлюються з копії (Priority: P1)

Копії баз створюються кожні 6 годин, а раз на тиждень одна з них автоматично відновлюється. Старі копії видаляються за розкладом.

**Why this priority**: Копія, яку не відновлювали, не гарантує нічого.

**Independent Test**: Видалити базу й відновити її в другому кластері.

**Acceptance Scenarios**:

1. **Given** базу видалено, **When** запущено відновлення, **Then** контрольні записи збігаються.
2. **Given** остання копія старша за 12 годин, **When** працює правило, **Then** черговий отримує алерт.
3. **Given** завершилася щотижнева перевірка, **When** кластер відновлення більше не потрібен, **Then** він видаляється разом із даними.
4. **Given** копія старша за свій строк, **When** працює правило сховища, **Then** копія видаляється, а новіші лишаються.
5. **Given** обліковий запис створення копій скомпрометовано, **When** він намагається видалити копію, **Then** сховище відмовляє.

### Edge Cases

- Диск Prometheus заповнений: старі дані видаляються, KEDA працює на останніх.
- Копія створена, але пошкоджена: щотижнева перевірка дає алерт.
- Одна причина дає багато алертів: вони групуються за сервісом.
- OpenBao відновлено без ключа: інструкція нагадує, де лежить ключ.

## Requirements

### Functional Requirements

- **FR-001**: Метрики для масштабування МАЮТЬ зберігатися в кластері.
- **FR-002**: Тексти запитів НЕ МАЮТЬ потрапляти в Datadog і системні журнали.
- **FR-003**: Кожен алерт МАЄ містити посилання на інструкцію.
- **FR-004**: Копії баз МАЮТЬ створюватися кожні 6 годин.
- **FR-005**: Копії МАЮТЬ зберігатися: шестигодинні 3 дні, щоденні 14 днів, щотижневі 8 тижнів.
- **FR-006**: Копії OpenBao МАЮТЬ зберігатися 14 днів.
- **FR-007**: Прострочені копії МАЮТЬ видалятися автоматично.
- **FR-008**: Обліковий запис створення копій НЕ МАЄ права їх видаляти.
- **FR-009**: Відновлення МАЄ перевірятися щотижня автоматично.
- **FR-010**: Середовище перевірки НЕ МАЄ бути доступним людям і агентам.
- **FR-011**: Журнал доступу без текстів МАЄ зберігатися 12 місяців.

### Key Entities

- **SLO**: показник, ціль, вікно.
- **Копія**: база, час, розмір, контрольна сума, строк зберігання, результат останнього відновлення.

## Success Criteria

### Measurable Outcomes

Етап завершено, коли виконано перші дві групи. Група Nebius перевіряється окремою задачею після появи облікового запису.

**Local**

- **SC-001**: Штучний збій дає алерт до 12 хвилин від початку.
- **SC-002**: База відновлюється в другому кластері без втрати контрольних записів.
- **SC-003**: Прострочені копії видаляються, чинні лишаються.
- **SC-004**: Контрольна фраза не знайдена в журналах і метриках.
- **SC-005**: 100% алертів мають інструкцію.

**Код prod без хмари**

- **SC-006**: Правила Datadog відповідають правилам Prometheus за назвами й порогами.

**Nebius**

- **SC-007**: Ті самі алерти надходять із Datadog.
- **SC-008**: Копії з'являються в іншому регіоні.

## Assumptions

- У local замість Datadog працюють Prometheus, Grafana і Loki.
- Qdrant і Neo4j можна перебудувати з джерел.

## Amendment 2026-12-30: model gateway usage

### User Story 4 - Model usage and estimated cost are visible (Priority: P2)

The team sees requests, errors, latency, tokens, time to first token and estimated cost by department.

**Independent Test**: Send requests with tokens of two departments on the demo cluster and see them separately on the dashboard.

**Acceptance Scenarios**:

1. **Given** the gateway serves requests, **When** the dashboard is opened, **Then** requests, errors, latency, tokens and time to first token are shown per route and model.
2. **Given** requests from two departments, **When** the dashboard is filtered by department, **Then** their usage and cost are shown separately.
3. **Given** a cost panel, **When** it is read, **Then** its title says that the value is an estimate and its description states the method.
4. **Given** a panel queries a metric that does not exist, **When** CI runs, **Then** the merge is blocked.

### Functional Requirements

- **FR-012**: The gateway dashboard MUST show requests, errors, latency, tokens, time to first token and cost by department.
- **FR-013**: Cost MUST be labelled as an estimate.
- **FR-014**: Dashboards MUST be stored as code in `observability/dashboards/`, with consistent titles, units, layout and department, route and model filters.
- **FR-015**: CI MUST reject a panel that queries a metric which no platform component exposes.
- **FR-016**: Department labels MUST come from the verified token group (005 T012) and MUST NOT identify an employee.

### Success Criteria

**Local**

- **SC-009**: After a test load on the demo cluster, every panel of the gateway dashboard returns data.
- **SC-010**: A panel with a non-existent metric fails CI.
