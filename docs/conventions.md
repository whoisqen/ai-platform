# Домовленості

## Тести

- Кожна перевірка запускається ціллю `make test-<назва>` у `Makefile`. Назва складається з малих латинських літер, цифр і дефісів.
- `make test` запускає всі цілі `test-*`, крім тестів образів, `test-cluster` і мережевих (див. нижче). Список будується з `Makefile`, тому нову ціль не треба дописувати окремо.
- Правило цілі пишеться з назвою на початку рядка: `test-<назва>:`.
- Задача T023 етапу 001 називає команду `make infra-test`: ціллю є `test-infra`, а `infra-test` лишається її псевдонімом.
- `checks-test` запускає ті самі тести, що й `make test`, крім `test-infra*`. Тести `test-infra*` виконує `infra.yml` ціллю `infra-test`.
- `test-policies` запускає `kyverno test` для `policies/images/tests` без кластера й входить у `make test` і `checks-test`.
- `test-models` перевіряє каталог і чарт моделей, ціни `serving/prices.yaml` та завантаження ваг, межу пам'яті на картці (`scripts/checks/gpu-budget.py`) і `.github/workflows/models.yml`, `test-quality` схему результату тестів моделей, правила оцінки й набори питань, а `test-schedule` розклад `serving/schedule.yaml`. `test-release` перевіряє погіршені версії та порівняння `scripts/models/compare.py` із залежностями `tests/quality/requirements.txt`. Кожна з цих цілей ставить залежності за хешами у своє оточення `.local/venv-*`, тому перший запуск потребує доступу до PyPI.
- `test-demo-questions`, `test-assistants`, `test-users` і `test-dashboards` перевіряють демопитання, описи асистентів, тестових користувачів `local` і панелі Grafana без сторонніх залежностей.
- `test-nightly` статично перевіряє `.github/workflows/nightly.yml`, `test-local-runbook` команди й повідомлення в `docs/runbooks/local.md`, а `test-metric-names` назви метрик симулятора та vLLM без Docker.
- `test-example-app` перевіряє приклад застосунку без кластера й потребує `helm` і `kyverno` у `PATH`.
- `test-mcp-servers` запускає `go vet`, перевірку `gofmt` і `go test -race` для `apps/mcp-servers`.
- `test-policy-signatures` перевіряє підписи на сторонніх публічних образах і потребує мережі GHCR та Sigstore, тому не входить ні в `make test`, ні в `checks-test`. Локально її запускають після зміни `policies/` або версії `kyverno`. У CI це окремий крок `checks.yml`, який працює лише коли pull request або push у main змінює `policies/`, `mise.toml` чи `mise.lock`.
- `test-keda` (`tests/gitops/keda_test.sh`) перевіряє чарт KEDA без кластера, але завантажує його архів із `kedacore.github.io`, тому не входить ні в `make test`, ні в `checks-test`. Локально її запускають після зміни `platform/gpu/keda/`, тесту, політики образів або версій інструментів. У CI це окремий крок `checks.yml`, який працює лише коли pull request або push у main змінює `platform/gpu/keda/`, `tests/gitops/keda_test.sh`, `policies/images/public-images.yaml`, `mise.toml` чи `mise.lock`.
- `test-argocd` (`tests/gitops/argocd_test.sh`) перевіряє чарт Argo CD без кластера, але завантажує його архів із `argoproj.github.io`, тому не входить ні в `make test`, ні в `checks-test`. Локально її запускають після зміни `platform/delivery/argocd/`, тесту, політики образів, `scripts/local/up.sh` або версій інструментів. У CI це окремий крок `checks.yml`, який працює лише коли pull request або push у main змінює `platform/delivery/argocd/`, `tests/gitops/argocd_test.sh`, `policies/images/public-images.yaml`, `scripts/local/up.sh`, `mise.toml` чи `mise.lock`.
- `test-postgres` (`tests/gitops/postgres_test.sh`) так само перевіряє чарт оператора CloudNativePG і завантажує його архів із `cloudnative-pg.github.io`, тому не входить ні в `make test`, ні в `checks-test`. Локально її запускають після зміни `platform/data/postgres/`, тесту, політики образів, `scripts/local/up.sh` або версій інструментів. У CI це окремий крок `checks.yml`, який працює лише коли pull request або push у main змінює `platform/data/postgres/`, `tests/gitops/postgres_test.sh`, `policies/images/public-images.yaml`, `scripts/local/up.sh`, `mise.toml` чи `mise.lock`.
- `test-loki` (`tests/gitops/loki_test.sh`) перевіряє чарт Loki без кластера й завантажує його архів із `grafana-community.github.io`, тому не входить ні в `make test`, ні в `checks-test`. Локально її запускають після зміни `platform/monitoring/loki/`, тесту, політики образів, `scripts/local/up.sh` або версій інструментів. У CI це окремий крок `checks.yml`, який працює лише коли pull request або push у main змінює `platform/monitoring/loki/`, `tests/gitops/loki_test.sh`, `policies/images/public-images.yaml`, `scripts/local/up.sh`, `mise.toml` чи `mise.lock`.
- `test-prometheus` і `test-grafana` (`tests/observability/`) перевіряють чарти без кластера, завантажують їхні архіви з `prometheus-community.github.io` і `grafana-community.github.io` та схеми Kubernetes для `kubeconform`, тому не входять ні в `make test`, ні в `checks-test`. PyYAML ставиться за хешами з `observability/alerts/tests/requirements.txt` у `.local/venv-monitoring`, тому потрібен і доступ до PyPI. Локально їх запускають після зміни `platform/monitoring/prometheus/` чи `platform/monitoring/grafana/`, `observability/`, тесту, політики образів або версій інструментів. У CI це окремий крок `checks.yml`, який працює лише коли pull request або push у main змінює чарт сервісу, `observability/`, його тест, `policies/images/public-images.yaml`, `mise.toml` чи `mise.lock`.
- `test-external-secrets` (`tests/gitops/external_secrets_test.sh`) перевіряє чарт External Secrets і Reloader без кластера й завантажує архіви з `github.com` та `stakater.github.io`, тому не входить ні в `make test`, ні в `checks-test`. Локально її запускають після зміни `platform/security/external-secrets/`, тесту, політики образів, `scripts/local/up.sh` або версій інструментів. У CI це окремий крок `checks.yml`, який працює лише коли pull request або push у main змінює `platform/security/external-secrets/`, `tests/gitops/external_secrets_test.sh`, `policies/images/public-images.yaml`, `scripts/local/up.sh`, `mise.toml` чи `mise.lock`.
- `test-ingress` (`tests/gitops/ingress_test.sh`) перевіряє шлюз, сертифікати й Gateway API без кластера, але завантажує чарти з `charts.jetstack.io` і `helm.cilium.io` та CRD з GitHub, тому не входить ні в `make test`, ні в `checks-test`. Локально її запускають після зміни `platform/network/ingress/`, `platform/network/cilium/`, тесту, політики образів, `scripts/local/up.sh` або версій інструментів. У CI це окремий крок `checks.yml`, який працює лише коли pull request або push у main змінює `platform/network/ingress/`, `platform/network/cilium/`, `tests/gitops/ingress_test.sh`, `policies/images/public-images.yaml`, `scripts/local/up.sh`, `mise.toml` чи `mise.lock`.
- `test-drift` (`tests/gitops/drift_test.sh`) renders every application of `clusters/local` and checks it without a cluster. It downloads charts, schemas and PyYAML, yet it is part of `make test` and `checks-test`, so both need network access. The live part (`AIP_LIVE=1`) is run by hand against the local cluster.
- `test-local-up` (`scripts/local/up_test.sh`) перевіряє, який порт `up.sh` публікує для кожного профілю, без Docker.
- `test-alerts` перевіряє правила алертів і запускає `promtool`, який має бути в `PATH`. PyYAML ставиться за хешами з `observability/alerts/tests/requirements.txt` у `.local/venv-alerts`, тому перший запуск потребує доступу до PyPI.
- Тести образів не входять ні в `make test`, ні в `checks-test`, бо потребують Docker і готових образів:
  - `test-mcp-servers-image` (`apps/mcp-servers/smoke_test.sh`) перевіряє вже зібраний образ MCP-серверів (`MCP_SERVERS_IMAGE`, типово `mcp-servers:dev`) і потребує Docker та `curl`;
  - `test-simulator-metrics` запускає `tests/scaling/metrics_test.py` із `SIMULATOR_LIVE=1`: піднімає образ симулятора з чарту, тому потребує Docker і доступу до реєстру образу; у CI не запускається;
  - `test-images` перевіряє опубліковані образи й запускається окремо після публікації;
  - `test-local-model` і `test-demo-data` перевіряють уже зібрані локально образи (`LOCAL_MODEL_IMAGE` і `DEMO_DATA_IMAGE`, типово `local-model:dev` і `demo-data:dev`); `local-model` під час тесту займає до кількох гігабайтів пам'яті. У CI `image.yml` запускає `smoke_test.sh` образу після збірки amd64 і до публікації.
- `test-cluster` (`tests/cluster/local_test.sh`) піднімає й видаляє живий кластер у Docker, тому не входить ні в `make test`, ні в `checks-test` і не запускається в CI pull request. Запускається окремо.
- Кластером керують `make local`, `make local-down` і `make local-purge` з параметром `PROFILE` (`local`, `local-lite`, `ci`; типово `local`). `local` спершу виконує `doctor`.
- Файли тестів мають назву `<тема>_test.<розширення>`, їх розміщення визначає [structure.md](structure.md).
- Перший тест сценарію додає свою ціль.

## Структура репозиторію

`make test-structure` запускає тести перевірки та `python3 scripts/checks/structure.py`. Перевірка читає [structure.md](structure.md) і виходить із кодом 1, якщо файл лежить не на місці.

## Версії інструментів

Після зміни версії в `mise.toml` виконати `mise lock --platform linux-x64,linux-arm64`, інакше CI зупиниться.

## Перевірки перед комітом

Хуки з `.pre-commit-config.yaml` вмикаються один раз на клон:

```bash
mise install
mise exec -- pre-commit install
```

Хуки `shellcheck`, `actionlint` і `gitleaks` беруть програми з `PATH`, тому під час `git commit` інструменти mise мають бути активовані (`mise activate`), або коміт робиться через `mise exec -- git commit`. Усі файли перевіряє `mise exec -- pre-commit run --all-files`.

## Names in the cluster

- An application has one name everywhere: the directory in `platform/<group>/<name>/` or `apps/<name>/`, the file `clusters/<profile>/apps/<name>.yaml` and `metadata.name` of its `Application`. Exception: `local-chat` and `local-simulator` are releases of `serving/chart`.
- The Helm release name equals the application name unless `spec.source.helm.releaseName` says otherwise.
- A model has one name: the catalog entry, its release and Service, and the `model` field of the gateway route.
- Namespaces are lowercase with hyphens and are set in `spec.destination.namespace`.
- A CronJob that makes a six-hourly backup has `backup` in its name. Other tiers add `-daily` or `-weekly`. The alert `backup.job_last_success` selects jobs by these names.

## Labels

| Label | On | Meaning |
| --- | --- | --- |
| `app.kubernetes.io/name` | workloads and pods | Component name; network policies select pods by it |
| `app.kubernetes.io/instance` | workloads and pods | Release or database that owns the pod |
| `app.kubernetes.io/component` | workloads and pods | Part of an application with several parts |
| `ai-platform/pool` | GPU nodes and model pods | Node pool |
| `ai-platform/gpu-type` | GPU nodes | Card type |
| `ai-platform/gateway-access: "true"` | namespaces | The namespace may attach routes to the `platform` Gateway |
| `ai-platform/engine` | model pods | Model server from the catalog entry |

Labels never carry an employee name, an address or any request content.

## Sync waves

- Every `Application` except `root` has the annotation `argocd.argoproj.io/sync-wave`, and the value matches the table in [waves.md](../platform/delivery/argocd/waves.md). `make test-drift` compares them.
- A new application gets a wave after everything it depends on. Add its row to `waves.md` in the same change.
- A chart may order its own resources with the same annotation; these waves apply only inside that application.
- Every `Application` enables `automated` with `prune` and `selfHeal`. `/spec/replicas` is ignored only where an autoscaler owns the replicas.
