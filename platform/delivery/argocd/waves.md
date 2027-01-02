# Хвилі синхронізації

Порядок задає анотація `argocd.argoproj.io/sync-wave` на `Application` у `clusters/<профіль>/apps/`. Застосунок `root` починає наступну хвилю, коли всі застосунки попередньої стали Healthy. Це працює завдяки перевірці здоров'я `Application` у `values.yaml`.

| Хвиля | Застосунки | Чому тут |
| --- | --- | --- |
| 1 | `prometheus` | Джерело метрик для KEDA |
| 2 | `keda` | CRD `ScaledObject` мають з'явитися до моделей |
| 3 | `ingress` | cert-manager потрібен для сертифіката вебхука Agent Router |
| 4 | `agent-router` | Контролери та CRD шлюзу моделей |
| 5 | `local-chat`, `local-simulator`, `local-simulator-next`, `example` | Застосунки |
| 6 | `gateway` | Лише після контролера: інакше под Envoy стартує без `extProc` |
| 7 | `kyverno`, `postgres`, `model-canary` | Платформні сервіси після наскрізного шляху: їхній збій його не блокує; `postgres` створює простір імен для секретів |
| 8 | `external-secrets`, `gateway-admission` | `external-secrets` стежить за простором імен `postgres`; `gateway-admission` needs the CRDs of `kyverno` |
| 9 | `openbao` | Мережеві правила відкривають його лише для подів External Secrets |
| 10 | `loki`, `grafana`, `keycloak` | Спостережуваність; `grafana` читає `prometheus`. `keycloak` needs `postgres` and `ingress` |
| 11 | `qdrant` | Vector index of spec 007, only in `local`; its failure holds back only the chat demo |
| 13 | `indexer`, `mcp` | Document search of the chat demo, only in `local`; need `qdrant`, `postgres` and `keycloak` |
| 14 | `librechat` | Department chat, only in `local`; needs `keycloak` and the model gateway |
| 15 | `cluster-autoscaler` | Simulated GPU nodes, only in `local`; last, so its failure holds back nothing |

## Applications of other profiles

`local-lite` and `ci` use the waves of the table and drop one of the two models. `prod` keeps the wave of every shared application; applications that only `prod` has:

- wave 0: `storage`, before anything that claims a volume;
- wave 2: `gpu-operator`, before the models;
- wave 5: `deepseek`, `qwen-closed`, `qwen-shared`;
- wave 10: `alertmanager`, `datadog`.

Cilium і `local-path` ставить `scripts/local/up.sh` до Argo CD, тому їх тут немає. Усередині застосунку `ingress` свої хвилі задає його чарт.

Новий застосунок отримує хвилю після всього, від чого він залежить; `tests/gitops/drift_test.sh` звіряє цю таблицю з маніфестами.
