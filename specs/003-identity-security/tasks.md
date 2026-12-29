# Tasks: Доступ, секрети й мережа

**Input**: [spec.md](./spec.md), [plan.md](./plan.md), [research.md](./research.md), [groups.md](./contracts/groups.md)

`[P]` означає, що задачу можна виконувати паралельно. `[US1]` вказує на сценарій зі spec.md. Тести пишуться першими.

## Phase 1: Setup

- [x] T001 Додати по одному тестовому користувачу на кожну групу й одного без групи в `clusters/local/users.yaml`

## Phase 2: Foundational

Блокує всі сценарії нижче.

- [x] T002 Описати всі секрети, їхніх власників і відновлення в `docs/secrets.md`
- [x] T003 Встановити оператор PostgreSQL у `platform/data/postgres/`

## Phase 3: User Story 1 - Секрети поза Git (P1)

**Goal**: Сервіси отримують секрети з OpenBao. Після перезапуску сховище відкривається без людини.

**Independent Test**: Перезапустити OpenBao й перевірити, що сервіс отримує новий секрет.

- [x] T004 [US1] Написати тест: сховище розпечатується, секрет оновлюється, відкритий секрет у маніфесті відхиляється, у `tests/secrets/unseal_test.sh`
- [x] T005 [US1] Генерувати ключ розпечатування для local поза Git у `scripts/local/keys.sh`
- [x] T006 [US1] Розгорнути OpenBao з автоматичним розпечатуванням у `platform/security/openbao/`
- [ ] T007 [US1] Описати розпечатування через KMS для prod у `infra/modules/kms/`
- [x] T008 [US1] Розгорнути External Secrets й автоматичний перезапуск подів після зміни секрету в `platform/security/external-secrets/`
- [ ] T009 [US1] Генерувати початкові паролі в OpenBao; `make local` наприкінці показує адреси й тестові облікові записи, у `scripts/local/bootstrap-secrets.sh`
- [ ] T010 [P] [US1] Додати пошук секретів у комітах у `.github/workflows/checks.yml`
- [x] T011 [P] [US1] Заборонити відкриті секрети в env і ConfigMap, дозволивши `secretKeyRef`, у `policies/secrets/`

## Phase 4: User Story 2 - Один вхід і права за групами (P1)

**Goal**: Працівник входить один раз і бачить лише те, що відкрито його відділу.

**Independent Test**: Увійти двома тестовими користувачами й порівняти доступ.

- [x] T012 [US2] Написати тести входу й заборон для кожної групи та вимкнення працівника за 15 хвилин у `tests/access/groups_test.py`
- [ ] T013 [US2] Розгорнути Keycloak і PostgreSQL у `platform/security/keycloak/`. Add the database to `backup.databases` in `platform/data/postgres/` with a read-only role for the dump, and allow 5432 from the backup pods
- [ ] T014 [US2] Описати групи, клієнтів, строк сесій і другий фактор за `contracts/groups.md` у `infra/modules/keycloak/`; для local застосовувати з `infra/envs/local/services/` під час `make local`
- [ ] T015 [P] [US2] Підключити Argo CD до Keycloak у `platform/delivery/argocd/`

## Phase 5: User Story 3 - Закрита мережа (P1)

**Goal**: Сервіс спілкується лише з тими адресами, які йому потрібні.

**Independent Test**: Спробувати з пода моделі відкрити адресу в інтернеті та чужий сервіс.

- [ ] T016 [US3] Написати тести напрямків для тестових подів із мітками моделі та сервісу й приклади політик подів у `tests/network/policies_test.sh` і `policies/pods/tests/`
- [ ] T017 [US3] Заборонити весь трафік за замовчуванням у `policies/network/default-deny.yaml`
- [ ] T018 [US3] Описати дозволені напрямки кожного сервісу поруч із його чартом у `platform/*/*/network-policy.yaml`
- [x] T019 [P] [US3] Додати політики root, лімітів і привілеїв у `policies/pods/`
- [ ] T028 [US3] Описати вузькі винятки для системних подів (Cilium, CSI prod, helper-pod local-path) до ввімкнення політик, у `clusters/*/policies.yaml`

## Phase 6: User Story 4 - VPN і вхід без Keycloak (P2)

**Goal**: Працівники заходять через VPN. Адміністратор може ввійти, навіть коли Keycloak не працює.

**Independent Test**: Вимкнути Keycloak і пройти інструкцію входу адміністратора.

- [ ] T020 [US4] Перевірити в local вхід до API без Keycloak: `tests/access/admin_access_test.sh`
- [ ] T021 [US4] Описати сервер NetBird, його встановлення, правила й копію бази в S3 кожні 6 годин із самого сервера в `infra/modules/netbird/`
- [ ] T022 [US4] Додати змінну тимчасового доступу з однієї адреси зі строком дії в `infra/modules/network/`
- [ ] T023 [US4] Написати інструкцію входу без Keycloak і відновлення VPN у `docs/runbooks/admin-access.md`
- [ ] T024 [US4] Видавати права адміністратора на годину із записом дії: `platform/security/admin-access/`

## Phase 7: Polish & Cross-Cutting Concerns

- [ ] T025 Перевірити модель загроз і записати залишкові ризики в `docs/threat-model.md`

## Phase 8: Перевірка на Nebius

Потребує облікового запису й бюджету. Не входить в умову завершення етапу.

- [ ] T026 Перевірити VPN, другий фактор і стан пристрою: `docs/verification/nebius-access.md`
- [ ] T027 Пройти вхід адміністратора при вимкненому Keycloak: `docs/verification/nebius-access.md`

## Dependencies & Execution Order

- Етап залежить від: 001, 002.
- Setup, потім Foundational, далі сценарії в порядку фаз.
- У межах сценарію спершу тест, потім реалізація в порядку номерів; `[P]` можна брати паралельно.
- Polish виконується після всіх сценаріїв.

## Implementation Strategy

Перша корисна частина: сценарій 1 «Секрети поза Git». Після неї етап можна показувати, решта сценаріїв додається по одному.
