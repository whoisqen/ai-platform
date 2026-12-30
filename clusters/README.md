# Профілі кластера

Профіль визначає кількість вузлів і набір компонентів. Профілі відрізняються значеннями, а не окремими копіями чартів: `platform/` описує сервіс, `clusters/` вирішує, у якому профілі він працює.

## Стан

Кластери профілів `local`, `local-lite` і `ci` створює `make local` (параметр `PROFILE`) за конфігурацією з `talos/local/` та `talos/ci/`.

Крім цього файлу, є `local/users.yaml` (вигадані тестові користувачі для `local`, ще ніде не застосовуються), його тест `local/users_test.py`, а також застосунки Argo CD: `local/root.yaml` і `local/apps/` (`prometheus`, `grafana`, `loki`, `keda`, `ingress`, `agent-router`, `gateway`, `local-chat`, `local-simulator`, `external-secrets`, `openbao`, `kyverno`, `gateway-admission`, `postgres`, [приклад](../platform/delivery/example/README.md)). Порядок описано у [waves.md](../platform/delivery/argocd/waves.md). Keycloak у цей демонстраційний набір не входить. `make local` встановлює Argo CD і застосовує `local/root.yaml`; `make demo` додатково перевіряє результат ([runbook](../docs/runbooks/local.md#demo)).

| Що | Стан |
| --- | --- |
| Кластери `local` і `ci` в `talos/local/` та `talos/ci/` | є, етап 001 |
| `make local`, `make local-down`, `make local-purge` | є, етап 001 |
| Набори застосунків у `clusters/<профіль>/` | є лише демонстраційний набір `local`, етап 002, T009 |
| `prod` у хмарі | кластер не створювався; in `clusters/prod/apps/` there are only `kyverno` and `gateway-admission`, without `root.yaml` |

## Профілі

| Профіль | Де працює | Вузли | Моделі |
| --- | --- | --- | --- |
| `local` | Один комп'ютер без GPU й хмари | 3 вузли Talos у Docker | Мала Qwen на процесорі та симулятор vLLM |
| `local-lite` | Те саме, близько 12 ГБ вільної пам'яті | Зараз як `local`: 3 вузли | Мала Qwen |
| `ci` | Запускач GitHub | 1 | Симулятор |
| `prod` | Nebius, eu-south1 | 3 системні, VPN і 4 пули GPU | DeepSeek V4.1 Flash, Qwen4-35B |

## Особливості

- `local`: мережа Cilium. Замість Datadog працюють Prometheus, Grafana і Loki.
- `local-lite`: без Langfuse, ClickHouse і Neo4j. Чи вміститься в нього локальна модель із зображеннями, ще не перевірено.
- `ci`: тимчасовий кластер, у якому піднімаються лише змінені компоненти. Має вміщуватися в запускач із 4 ядрами, 16 ГБ пам'яті та 14 ГБ диска.
- `prod`: Prometheus разом із Datadog. Адреси, розміри й домени лежать у приватному репозиторії `ai-platform-config`, а не тут.

Виміри пам'яті, диска й часу записано в [docs/local-resources.md](../docs/local-resources.md). `local-lite` окремо не виміряно.

## Склад каталогу профілю

Запланований склад (див. [structure.md](../docs/structure.md)):

```text
clusters/<профіль>/
├── root.yaml       # перший застосунок Argo CD
├── apps/           # один файл на сервіс: версія й значення
└── policies.yaml   # винятки профілю
```

Заплановані винятки політик образів (етап 002, T023): тимчасовий ключ дозволено лише в `ci`, ключ розробника й локальний реєстр лише в `local`. `prod` усе це відхиляє.
