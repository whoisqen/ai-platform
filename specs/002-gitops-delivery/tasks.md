# Tasks: GitOps, CI/CD і перевірка образів

**Input**: [spec.md](./spec.md), [plan.md](./plan.md), [research.md](./research.md)

`[P]` означає, що задачу можна виконувати паралельно. `[US1]` вказує на сценарій зі spec.md. Тести пишуться першими.

## Phase 1: Setup

- [x] T001 Додати структуру `platform/`, `clusters/` і `policies/` із прикладом застосунку
- [x] T002 [P] Додати перевірку форматування YAML у `.yamllint.yaml`

## Phase 2: Foundational

Блокує всі сценарії нижче.

- [x] T003 Доповнити правила назв, міток і хвиль запуску в `docs/conventions.md`
- [ ] T004 Налаштувати вхідний шлюз Cilium Gateway API і сертифікати, для local адреси `*.localhost` з однаковою адресою Keycloak для браузера й подів, у `platform/network/ingress/`
- [x] T005 Запустити локальне Git-сховище поза кластером, звідки Argo CD читає коміти тестів і `make dev`, у `scripts/local/git.sh`
- [x] T006 Запустити локальний реєстр образів поза кластером у `scripts/local/registry.sh`

## Phase 3: User Story 1 - Стан кластера збігається з Git (P1)

**Goal**: Argo CD розгортає всі сервіси з репозиторію й повертає ручні зміни.

**Independent Test**: Змінити кількість реплік вручну й переконатися, що значення повернулося.

- [x] T007 [US1] Write the drift test in `tests/gitops/drift_test.sh` (live half in `drift_live.sh`): applications Synced, a manual change reverted, replicas set by autoscaling not counted as drift. `make test-drift` checks the rendered manifests and Argo CD settings, and runs the drift scenarios against a stub cluster
- [x] T008 [US1] Встановити Argo CD із `platform/delivery/argocd/`
- [x] T009 [US1] Описати набір застосунків для кожного профілю в `clusters/{local,local-lite,ci,prod}/`
- [x] T010 [US1] Задати порядок запуску хвилями синхронізації в `platform/delivery/argocd/waves.md` і маніфестах застосунків
- [x] T011 [US1] Ігнорувати `spec.replicas` лише в застосунках, де є HPA або ScaledObject, у маніфестах цих застосунків `clusters/*/`

## Phase 4: User Story 2 - Перевірка кожного pull request (P1)

**Goal**: Розробник отримує відповідь, чи можна зливати зміну, до її потрапляння в main.

**Independent Test**: Відкрити pull request із навмисною помилкою схеми й побачити червону перевірку.

- [x] T012 [US2] Додати приклади помилкових маніфестів і перевірку, що форк не отримує секретів, у `tests/ci/`
- [x] T013 [US2] Перевіряти схеми маніфестів і рендер чартів для всіх профілів у `.github/workflows/manifests.yml`
- [ ] T014 [US2] Піднімати профіль `ci` зі зміненими компонентами в `.github/workflows/cluster-ci.yml`
- [x] T015 [US2] Збирати образ pull request у тимчасовий реєстр і підписувати тимчасовим ключем у `scripts/ci/image.sh`
- [x] T016 [US2] Передавати в Argo CD SHA перевіреного коміту в `scripts/ci/deploy.sh`
- [x] T017 [US2] Add `make dev` in `scripts/local/dev.sh`: build the changed images into the local registry, sign them with a key created once in `.local/`, deploy the current branch. `make test-dev` checks the order of steps, the key and the refused profiles with stub tools
- [x] T018 [US2] Описати захист main і обов'язкові перевірки кодом у `infra/modules/github/`

## Phase 5: User Story 3 - Лише дозволені образи (P1)

**Goal**: Кластер запускає власні образи з правильним підписом і публічні з дозволених реєстрів за digest.

**Independent Test**: Спробувати запустити непідписаний образ і образ із чужого реєстру.

- [x] T019 [US3] Написати тести політик для чотирьох випадків у `policies/images/tests/`
- [x] T020 [US3] Встановити Kyverno в `platform/security/kyverno/`
- [x] T021 [US3] Перевіряти підпис, репозиторій, пайплайн і гілку власних образів у `policies/images/own-images.yaml`
- [x] T022 [US3] Описати дозволені реєстри й вимогу digest у `policies/images/public-images.yaml`
- [x] T023 [US3] Дозволити тимчасовий ключ профілю `ci`, а ключ розробника й локальний реєстр лише профілю `local` у `clusters/*/policies.yaml`; перевірити, що prod відхиляє все це

## Phase 6: User Story 4 - Відкат і оновлення версій (P2)

**Goal**: Інженер повертає попередню версію комітом, а оновлення надходять готовими pull request.

**Independent Test**: Випустити несправну версію й повернути попередню, виміряти час.

- [x] T024 [US4] Write the rollback time measurement in `tests/gitops/rollback_test.sh`. `make test-rollback` checks that a revert restores the previous manifests, and the timing and its limit against a stub cluster
- [x] T025 [US4] Налаштувати Renovate для чартів, образів і провайдерів у `renovate.json`
- [x] T026 [US4] Описати відкат і аварійну ручну зміну в `docs/runbooks/rollback.md`
- [x] T027 [P] [US4] Збирати чотири метрики DORA з подій GitHub у `scripts/reports/dora.py`

## Phase 7: User Story 5 - Застосування змін хмари (P2)

**Goal**: Перевірений план OpenTofu застосовується після схвалення, а щоденна перевірка показує розбіжності.

**Independent Test**: Запустити пайплайни проти тестового стану без хмари.

- [x] T028 [US5] Написати тест пайплайнів на стані без хмари в `tests/ci/infra_apply_test.sh`
- [x] T029 [US5] Зберігати план зашифрованим у S3, а не як артефакт GitHub, і застосовувати саме його після схвалення в захищеному середовищі; ключ VPN підключити після етапу 003; у `.github/workflows/infra-apply.yml`
- [x] T030 [US5] Запускати щоденний план і створювати задачу в приватному репозиторії конфігурації, а в публічному журналі показувати лише «є» або «немає», у `.github/workflows/infra-drift.yml`
- [x] T032 [US5] Описати оновлення Talos і Kubernetes: prod по одному вузлу, у `docs/runbooks/upgrade.md`

## Phase 8: Polish & Cross-Cutting Concerns

- [x] T033 Описати схему доставки в `docs/delivery.md`

## Phase 9: Перевірка на Nebius

Потребує облікового запису й бюджету. Не входить в умову завершення етапу.

- [ ] T034 Розгорнути застосунки на prod, записати стан у `docs/verification/nebius-gitops.md`

## Dependencies & Execution Order

- Етап залежить від: 001.
- Setup, потім Foundational, далі сценарії в порядку фаз.
- У межах сценарію спершу тест, потім реалізація в порядку номерів; `[P]` можна брати паралельно.
- Polish виконується після всіх сценаріїв.

## Implementation Strategy

Перша корисна частина: сценарій 1 «Стан кластера збігається з Git». Після неї етап можна показувати, решта сценаріїв додається по одному.
