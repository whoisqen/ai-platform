# Tasks: Кластер, інфраструктура як код і власні образи

**Input**: [spec.md](./spec.md), [plan.md](./plan.md), [research.md](./research.md), [autoscaler.md](./contracts/autoscaler.md)

`[P]` означає, що задачу можна виконувати паралельно. `[US1]` вказує на сценарій зі spec.md. Тести пишуться першими.

## Phase 1: Setup

- [x] T001 Створити каталоги верхнього рівня з коротким `README.md` у кожному за `docs/structure.md`
- [x] T002 Закріпити версії інструментів у `mise.toml`
- [x] T003 [P] Налаштувати перевірки перед комітом у `.pre-commit-config.yaml`

## Phase 2: Foundational

Блокує всі сценарії нижче.

- [x] T004 Описати профілі `local`, `local-lite` (без Langfuse, ClickHouse і Neo4j), `ci` (один вузол), `stage`, `prod` у `clusters/README.md`
- [x] T005 Описати назви цілей `make test-<назва>` і єдиний запуск тестів у `Makefile` та `docs/conventions.md`
- [x] T006 Додати загальні перевірки pull request у `.github/workflows/checks.yml`
- [x] T007 Перевіряти розміщення файлів за `docs/structure.md` у `scripts/checks/structure.py`

## Phase 3: User Story 1 - Локальний кластер однією командою (P1)

**Goal**: Інженер клонує репозиторій і піднімає робочий кластер на своєму комп'ютері без хмари та GPU.

**Independent Test**: На чистій машині виконати `make doctor` і `make local`, потім перевірити стан вузлів.

- [ ] T008 [US1] Написати перевірку створення кластера: вузли Ready, DNS працює, PVC отримує диск, перерваний запуск продовжується, `make local-down` видаляє контейнери, мережі й томи кластера, а кеш образів, Git, реєстр і S3 лишає до `make local-purge`, у `tests/cluster/local_test.sh`
- [ ] T009 [US1] Перевірити Cilium у Talos у Docker і записати результат у `specs/001-cluster-foundation/research.md`; якщо не працює, перейти на Talos у QEMU
- [ ] T010 [US1] Описати кластери без вбудованого CNI та kube-proxy: 3 вузли в `talos/local/cluster.yaml`, 1 вузол у `talos/ci/cluster.yaml`
- [ ] T011 [US1] Описати Cilium у `platform/network/cilium/` і встановлювати його до решти компонентів у `scripts/local/up.sh`; видалення описати в `scripts/local/down.sh` і `scripts/local/purge.sh`
- [ ] T012 [US1] Встановити local-path-provisioner як StorageClass для local у `platform/data/storage/local/`
- [ ] T013 [P] [US1] Додати кеш реєстрів для docker.io, ghcr.io, quay.io і registry.k8s.io у `talos/local/registry-mirrors.yaml`
- [ ] T014 [P] [US1] Написати перевірку вільної пам'яті, диска, портів і версій інструментів у `scripts/local/doctor.sh`
- [ ] T015 [US1] Додати цілі `doctor`, `local` з параметром `PROFILE`, `local-down`, `local-purge` у `Makefile`
- [ ] T016 [US1] Виміряти пам'ять і диск Talos та Cilium, записати в `docs/local-resources.md`; наступні етапи доповнюють таблицю

## Phase 4: User Story 2 - Власні образи в GitHub Packages (P1)

**Goal**: CI збирає, перевіряє, підписує й публікує власні образи. Користувач проєкту нічого не збирає.

**Independent Test**: Змінити код одного образу, злити зміну й перевірити підпис опублікованого образу.

- [x] T017 [US2] Написати перевірку підпису, SBOM і двох архітектур для опублікованого образу в `tests/images/verify_test.sh`
- [ ] T018 [US2] Створити спільний пайплайн збірки, сканування Trivy, SBOM і підпису Cosign у `.github/workflows/image.yml`
- [ ] T019 [P] [US2] Додати образ `local-model`: llama.cpp, мала Qwen із зображеннями й викликом інструментів, Qwen3-Embedding-0.6B, у `images/local-model/Dockerfile`; записати розмір і пам'ять
- [ ] T020 [P] [US2] Додати образ `demo-data` із синтетичними документами в `images/demo-data/Dockerfile`
- [ ] T021 [US2] Запускати збірку лише для змінених образів через `.github/workflows/images-changed.yml`
- [x] T022 [US2] Описати одноразове перемикання пакетів на публічний доступ у `docs/runbooks/packages.md`

## Phase 5: User Story 3 - Хмарна інфраструктура в коді (P2)

**Goal**: Інженер отримує план усієї хмарної частини: мережа, сервери, пули, сховища й права.

**Independent Test**: Запустити `make infra-test`: усі модулі проходять перевірку з імітацією провайдера.

- [x] T023 [US3] Написати тести модулів з імітацією провайдера в `infra/modules/*/tests/*.tftest.hcl` і додати ціль `make infra-test`
- [ ] T024 [US3] Описати два стани `cluster` і `services`: шифрування, блокування, версії 90 днів, копія в іншому регіоні, у `infra/envs/README.md`
- [x] T025 [P] [US3] Створити модуль мережі та правил доступу в `infra/modules/network/`
- [x] T026 [P] [US3] Створити модуль системного пулу й сервера VPN у `infra/modules/nodes/`
- [x] T027 [P] [US3] Створити модуль сховищ: S3, спільна файлова система для ваг, сховище копій баз в іншому регіоні, у `infra/modules/storage/`
- [x] T028 [P] [US3] Створити модулі DNS і сервісних облікових записів у `infra/modules/dns/` та `infra/modules/iam/`
- [ ] T029 [US3] Описати CSI-драйвер Nebius для prod у `platform/data/storage/prod/`
- [ ] T030 [US3] Зібрати окремий образ Talos для вузлів із GPU: опис розширень у `talos/prod/gpu-schematic.yaml`
- [ ] T031 [US3] Описати конфігурацію вузлів prod, завантаження образу й перший запуск кластера в `talos/prod/`
- [ ] T032 [US3] Описати середовища `stage` і `prod` зі змінними локації та типу GPU і сховищем стану S3 із шифруванням та блокуванням у `infra/envs/`
- [ ] T033 [US3] Додати перевірки формату, тестів, політик і секретів без друку плану в `.github/workflows/infra.yml`

## Phase 6: User Story 4 - Додавання й видалення серверів із GPU (P2)

**Goal**: Cluster Autoscaler створює сервер, коли поду бракує GPU, і видаляє порожній. Для Nebius потрібен власний адаптер.

**Independent Test**: Запустити адаптер проти імітації API Nebius і пройти сценарії додавання, видалення та помилок.

- [x] T034 [US4] Написати тести контракту `contracts/autoscaler.md` з імітацією API Nebius, зокрема зменшення цілі після браку місць, у `apps/nebius-autoscaler/internal/provider/provider_test.go`
- [x] T035 [US4] Реалізувати gRPC-сервер externalgrpc у `apps/nebius-autoscaler/cmd/main.go`
- [x] T036 [US4] Реалізувати групи вузлів, межі, повторні спроби, захист від дублікатів, передачу конфігурації Talos і `providerID` у `apps/nebius-autoscaler/internal/provider/`
- [x] T037 [US4] Повертати шаблон вузла з кількістю часток GPU для порожнього пулу в `apps/nebius-autoscaler/internal/provider/template.go`
- [ ] T038 [US4] Додати образ `nebius-autoscaler` у пайплайн збірки: `apps/nebius-autoscaler/Dockerfile`

## Phase 7: Polish & Cross-Cutting Concerns

- [ ] T039 Додати нічний запуск на чистій машині в `.github/workflows/nightly.yml`: до етапу 003 `local`, далі `local-lite` на більшому запускачі
- [ ] T040 [P] Описати усунення типових помилок запуску в `docs/runbooks/local.md`

## Phase 8: Перевірка на Nebius

Потребує облікового запису й бюджету. Не входить в умову завершення етапу.

- [ ] T041 Створити стани `cluster` і `services`, виміряти час: `infra/envs/prod/`
- [ ] T042 Перевірити CSI: диск переходить на інший вузол, результат у `docs/verification/nebius-csi.md`
- [ ] T043 Перевірити додавання й видалення сервера з GPU, результат у `docs/verification/nebius-autoscaler.md`
- [ ] T044 Запустити DeepSeek на добу, результат у `docs/verification/deepseek.md`

## Dependencies & Execution Order

- Етап залежить від: немає.
- Setup, потім Foundational, далі сценарії в порядку фаз.
- У межах сценарію спершу тест, потім реалізація в порядку номерів; `[P]` можна брати паралельно.
- Polish виконується після всіх сценаріїв.

## Implementation Strategy

Перша корисна частина: сценарій 1 «Локальний кластер однією командою». Після неї етап можна показувати, решта сценаріїв додається по одному.
