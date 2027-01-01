# Research: Чат, агент для коду й база знань

## Чат: LibreChat

**Decision**: Вхід через Keycloak, файли, MCP, асистенти.

**Rationale**: Не потрібен власний інтерфейс.

**Alternatives considered**: Open WebUI має обмеження ліцензії щодо зміни бренду.

## Права: на MCP-сервері

**Decision**: Сервер сам перевіряє токен і фільтрує дані.

**Rationale**: Модель не може розширити доступ.

**Alternatives considered**: Фільтр у клієнті можна обійти.

## Граф без LLM

**Decision**: Зв'язки беруться з коду й полів систем.

**Rationale**: Немає вигаданих зв'язків і витрат GPU.

**Alternatives considered**: Побудова моделлю охопила б більше тексту, але потребує перевірки.

## Обмеження агента: мережа й права

**Decision**: Роль читання та список дозволених адрес.

**Rationale**: Захист не залежить від поведінки моделі.

**Alternatives considered**: Заборони лише в інструкції модель може порушити.

## Черга подій: PostgreSQL

**Decision**: Події про зміни документів записуються в таблицю, індексатор забирає їх із неї. Пропущене знаходить щонічна звірка.

**Rationale**: Подія не губиться після перезапуску, а PostgreSQL уже працює. Потік малий: зміни документів компанії на 230 людей і один отримувач.

**Alternatives considered**: Kafka виправдана для великих потоків і багатьох незалежних отримувачів. Тут вона додала б сервіс, пам'ять і чергування без користі.

## Власний індексатор

**Decision**: Індексатор пишеться на Go; Qdrant, модель ембедингів і PostgreSQL беруться готовими.

**Rationale**: Потрібні права доступу за групами Keycloak на кожен фрагмент (FR-002, FR-003). За сторонніми оглядами, синхронізація прав в Onyx доступна лише в комерційній Enterprise Edition, а в MIT Community Edition конектор може бути тільки відкритим або закритим для всіх.

**Alternatives considered**: Onyx (права лише платно). LlamaIndex, Haystack і RAG API з LibreChat не перевірялися; RAGFlow і SWIRL пошук не охопив. Знайдені відкриті проєкти з правами доступу виглядають ранніми.

**Перевірено**: 2026-12-29, лише пошук за сторонніми джерелами ([wz-it](https://wz-it.com/en/blog/onyx-self-hosted-installation/), [eurokommerz](https://eurokommerz.at/blog/onyx-self-hosted-ai-search-sharepoint-confluence/)); офіційну документацію й код Onyx не читано.

## Обчислення: власний калькулятор і excelize

**Decision**: `calculate` є власним розбором виразів над `math/big.Rat`; `.xlsx` читає excelize, CSV читає стандартна бібліотека. Власні лише перевірки меж книги перед excelize.

**Rationale**: Потрібні точні десяткові суми й ліміти на розмір чисел та глибину. Парсер Go читає `^` як XOR, а `010` як вісімкове число. Стандартна бібліотека не читає `.xlsx`, а excelize не обмежує пам'ять на частини, рядки й клітинки.

**Alternatives considered**: Готові бібліотеки виразів не порівнювалися детально. SQL-рушій над таблицею додав би залежність і ще одну поверхню атаки.

## Неперевірене

- Сумісність `opencode-worktrees` із поточною версією OpenCode.
- Якість ембедингів для української; запасний варіант: Qwen3-Embedding-0.6B.
- Чи вміщується локальна модель із зображеннями в пам'ять `local-lite`; якщо ні, скани перевіряються лише в `local`.

## Кеш ембедингів

**Decision**: Вектор фрагмента шукається за хешем тексту, назвою й версією моделі ембедингів.

**Rationale**: Переіндексація після правки й щонічна звірка не рахують незмінні фрагменти повторно, GPU лишається чату.

**Обмеження**: Права доступу не кешуються. Фрагменти діляться за заголовками й абзацами, щоб вставка не зсувала всі межі.

**Alternatives considered**: Семантичний кеш відповідей відхилено через права доступу й застарілі відповіді.

## Coding agent action log: PostgreSQL, then zstd in S3

**Decision**: A collector outside the agent container writes append-only records to PostgreSQL, partitioned by day. After 30 days they are archived to S3 as zstd files and expire at 12 months of total age.

**Rationale**: PostgreSQL already runs, permissions can restrict writers to insert, and whole days can be dropped after archiving. A plugin with its own storage access would let the agent rewrite its history.

**Alternatives considered**: Loki (004 T006) is described as the local log store only. Datadog is external and would receive commands. A log file in the container can be edited by the agent.

**Unverified**: Whether OpenCode plugin hooks see every action, including denied ones and subagents, and can block an action that cannot be recorded. Whether S3 can deny deletion (see 004 research); with object versions as the fallback, old versions must expire too.

**Owner decision**: When the collector is unavailable, reads continue; changes and commands need a record in a bounded local queue, otherwise they are blocked. Stopping everything would halt work on a short outage; continuing without records would leave gaps.

**Unverified**: Where the queue runs so that the agent cannot write to it, for example a separate process next to the agent container, and how it reuses the Go `redact` package.

## Coding agent works only in a dedicated clone

**Owner decision**: The coding agent works only in a clone made for it, never in the developer's working clone. Nothing from that clone is run on the developer's computer without review, Git commands included.

**Rationale**: A read-only file mount under `.git` detaches when the host replaces the file, so the agent can then write it.

**Own code**: `apps/agent/container/workspace.py`, because Compose can only require that a file exists: it cannot clone without shared objects or refuse links in place of the checked files.

**Unverified**: The container behaviour, including the refusal by `docker compose up` on a clone without the marker.
