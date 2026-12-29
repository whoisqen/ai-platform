# Research: GitOps, CI/CD і перевірка образів

## Розгортання: Argo CD

**Decision**: Один застосунок верхнього рівня створює решту для вибраного профілю.

**Rationale**: Видно розбіжності та порядок запуску.

**Alternatives considered**: Flux легший, але не має вебінтерфейсу для чергових.

## Запускачі: лише GitHub

**Decision**: Власних запускачів у кластері немає.

**Rationale**: У публічному репозиторії чужий код міг би виконатися поруч із даними.

**Alternatives considered**: Власні запускачі швидші, але потребують приватного репозиторію й окремої мережі.

## Тимчасовий профіль ci

**Decision**: Один вузол, симулятор замість моделі, лише змінені компоненти.

**Rationale**: Повний `local` не вміщується в запускач.

**Alternatives considered**: Платний більший запускач лишається для нічної перевірки.

## Неперевірене

- Точний час перевірки pull request стане відомий після виконання T-завдань цього етапу.

## Політики образів: типи Kyverno

**Decision**: `ImageValidatingPolicy` для власних образів і `ValidatingPolicy` для публічних.

**Rationale**: Kyverno 1.20 більше не виконує `ClusterPolicy`.

**Alternatives considered**: Старіша версія Kyverno з `ClusterPolicy`.

## DORA metrics

**Decision**: A small script (`scripts/reports/dora.py`) derives the four metrics from GitHub pull requests.

**Rationale**: The task needs only merged pull requests and reverts, so no extra service has to run. The numbers are a proxy: direct pushes and fixes without a revert are not visible.

**Alternatives considered**: Dedicated DORA products need their own deployment and database. They were not tried.
