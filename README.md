# AI Platform

Внутрішня AI-платформа на Kubernetes: чат для відділів, агент для розробників і пошук у документах компанії на власних моделях. Розрахована на 230 працівників, з них 130 розробників. Асистенти й агенти працюють із репозиторіями, графом сервісів, станом інфраструктури та внутрішніми системами з правами працівника.

Договори з клієнтами забороняють передавати їхні код і дані стороннім AI-сервісам, тому моделі працюють на серверах у ЄС під керуванням компанії. GPU вмикаються за розкладом і навантаженням, уся інфраструктура описана в Git.

> Стан: триває етап 001. `make local` піднімає локальний кластер Talos, застосунків платформи в ньому ще немає.

## Профілі

| Профіль | Де працює | Моделі |
| --- | --- | --- |
| `local` | Один комп'ютер, без GPU й хмари | Мала Qwen на процесорі та симулятор vLLM |
| `local-lite` | Те саме, близько 12 ГБ вільної пам'яті, без Langfuse, ClickHouse і Neo4j | Мала Qwen |
| `ci` | Запускач GitHub | Симулятор |
| `stage` | Nebius, створюється перед релізом | Як у prod |
| `prod` | Nebius, eu-south1 | DeepSeek V4.1 Flash, Qwen4-35B |

## Основні інструменти

- Інфраструктура: Talos Linux, OpenTofu, Cluster Autoscaler
- Доставка: Argo CD, GitHub Actions, Kyverno, Cosign, Renovate
- Мережа й доступ: Cilium, Keycloak, OpenBao, NetBird
- Моделі: vLLM, Agent Router, KEDA, Argo Workflows
- Дані: LibreChat, Qdrant, Neo4j, PostgreSQL
- Спостереження: Prometheus, Grafana, Datadog, Langfuse

## Етапи

| № | Етап | Залежить від | Задач |
| --- | --- | --- | --- |
| [001](specs/001-cluster-foundation/spec.md) | Кластер, інфраструктура як код і власні образи | немає | 44 |
| [002](specs/002-gitops-delivery/spec.md) | GitOps, CI/CD і перевірка образів | 001 | 35 |
| [003](specs/003-identity-security/spec.md) | Доступ, секрети й мережа | 001, 002 | 27 |
| [004](specs/004-observability-backup/spec.md) | Моніторинг, алерти й резервні копії | 002, 003 | 28 |
| [005](specs/005-model-serving/spec.md) | Сервінг моделей, каталог і шлюз | 002, 003, 004 | 32 |
| [006](specs/006-gpu-autoscaling/spec.md) | Розклад і масштабування GPU | 001, 003, 004, 005 | 27 |
| [007](specs/007-assistants-knowledge/spec.md) | Чат, агент для коду й база знань | 003, 004, 005, 006 | 46 |
| [008](specs/008-model-release/spec.md) | Випуск моделей: тести, canary і відкат | 005, 006, 007 | 22 |
| [009](specs/009-load-recovery/spec.md) | Навантаження, відновлення й контроль витрат | 001–008 | 22 |

Хід роботи видно в [issues](../../issues) і [milestones](../../milestones). Де що лежить: [structure.md](docs/structure.md). Принципи проєкту: [constitution.md](.specify/memory/constitution.md).
