# Єдина точка запуску команд: кожна ціль test-<назва> автоматично входить до make test.
# Винятки запускають окремо: IMAGE_TESTS потребують Docker і готових образів, DOCKER_TESTS лише Docker, CLUSTER_TESTS піднімають живий кластер, NETWORK_TESTS мережі (GHCR, Sigstore, схеми Kubernetes, репозиторії чартів).
TEST_TARGETS := $(sort $(shell sed -n 's/^\(test-[a-z0-9-]*\):.*/\1/p' $(MAKEFILE_LIST)))

.PHONY: test checks-test infra-test doctor local local-down local-purge dev demo $(TEST_TARGETS)

IMAGE_TESTS := test-images test-local-model test-demo-data test-mcp-servers-image test-simulator-metrics
CLUSTER_TESTS := test-cluster test-demo test-load test-chaos test-scaling test-disaster
DOCKER_TESTS := test-local-services test-local-s3 test-indexer-postgres test-search-qdrant test-restore-mongo test-local-search test-gateway-file-limits test-gateway-unique-keys test-gateway-runtime test-graph test-knowledge
NETWORK_TESTS := test-image-sign test-policy-profiles test-qdrant test-policy-signatures test-keda test-argocd test-postgres test-gpu-operator test-alertmanager test-loki test-prometheus test-grafana test-external-secrets test-ingress test-secrets test-datadog test-nodes test-langfuse

# Цілі test-infra* виконує infra.yml, решту checks.yml.
INFRA_TESTS := $(filter test-infra%,$(TEST_TARGETS))

test: $(filter-out $(IMAGE_TESTS) $(CLUSTER_TESTS) $(DOCKER_TESTS) $(NETWORK_TESTS),$(TEST_TARGETS))

checks-test: $(filter-out $(IMAGE_TESTS) $(CLUSTER_TESTS) $(DOCKER_TESTS) $(NETWORK_TESTS) $(INFRA_TESTS),$(TEST_TARGETS))

test-structure:
	python3 scripts/checks/structure_test.py
	python3 scripts/checks/structure.py

test-changed-images:
	python3 scripts/ci/changed_images_test.py

test-image-publish:
	python3 scripts/ci/image_publish_test.py

test-images:
	tests/images/verify_test.sh

test-doctor:
	bash tests/cluster/doctor_test.sh

test-local-pins:
	bash tests/images/cluster_images_test.sh

# Stub cluster and stub OpenBao; no Docker needed.
test-bootstrap-secrets:
	bash scripts/local/bootstrap_secrets_test.sh

# Stubs of the cluster and OpenTofu.
test-chat-secrets:
	bash scripts/local/chat_secrets_test.sh

# Render of the search and indexer charts; needs helm and kyverno.
test-local-profile:
	python3 -m venv .local/venv-profile
	.local/venv-profile/bin/pip install -q --require-hashes -r scripts/ci/requirements.txt
	.local/venv-profile/bin/python -B tests/knowledge/local_profile_test.py

# Real Qdrant and PostgreSQL in Docker; stops only what it started.
test-local-search:
	python3 -m venv .local/venv-profile
	.local/venv-profile/bin/pip install -q --require-hashes -r scripts/ci/requirements.txt
	.local/venv-profile/bin/python -B tests/knowledge/local_search_test.py

# Stubs of the cluster, OpenTofu and the Keycloak API.
test-realm:
	bash scripts/local/realm_test.sh

# Only the S3 container, as a user who is not the owner of the image files; needs Docker.
test-local-s3:
	bash scripts/local/s3_test.sh

# Cluster arguments per profile; no Docker needed.
test-local-up:
	bash scripts/local/up_test.sh

test-demo-questions:
	python3 images/demo-data/questions_test.py

test-assistants:
	python3 -B assistants/tests/assistants_test.py

# Лише стандартна бібліотека: формат замірів і ноутбук Colab.
test-bench:
	python3 -B serving/bench/tests/report_test.py

# Offline part only; the live part needs AIP_LIVE=1 and a running Keycloak (see platform/security/keycloak/README.md).
test-groups:
	AIP_LIVE= python3 -B tests/access/groups_test.py

test-keycloak:
	tests/gitops/keycloak_test.sh

test-users:
	python3 clusters/local/users_test.py

test-dashboards:
	python3 -B observability/dashboards/dashboards_test.py

test-example-app:
	tests/gitops/example_app_test.sh

test-nightly:
	python3 -B scripts/ci/nightly_test.py

test-local-runbook:
	python3 -B scripts/checks/local_runbook_test.py

test-disaster-runbook:
	python3 -B scripts/checks/disaster_runbook_test.py

# Every success criterion of every stage has a status and evidence in docs/verification/summary.md.
test-stage-summary:
	python3 -B scripts/checks/stage_summary_test.py

# Порожній SIMULATOR_LIVE, щоб успадковане значення не запустило Docker.
test-metric-names:
	SIMULATOR_LIVE= python3 -B tests/scaling/metrics_test.py

# Той самий файл разом із живим симулятором: потрібні Docker і образ із чарту.
test-simulator-metrics:
	SIMULATOR_LIVE=1 python3 -B tests/scaling/metrics_test.py

# Needs gitleaks on PATH.
test-secret-scan:
	python3 -B tests/ci/secret_scan_test.py

test-fork-secrets:
	python3 -m venv .local/venv-manifests
	.local/venv-manifests/bin/pip install -q --require-hashes -r scripts/ci/requirements.txt
	.local/venv-manifests/bin/python -B tests/ci/fork_secrets_test.py

test-workflow-targets:
	python3 -B tests/ci/workflow_targets_test.py

# Test selection of checks.yml: assignment, shards and mapping rules; offline.
test-selection:
	python3 -B tests/ci/test_select_test.py

PROFILE ?= local

doctor:
	@command -v mise >/dev/null || { echo "make doctor: mise is not installed or not on PATH" >&2; exit 1; }
	PROFILE="$(PROFILE)" mise exec -- scripts/local/doctor.sh

local: doctor
	PROFILE="$(PROFILE)" mise exec -- scripts/local/up.sh

# Builds, signs and deploys the current branch into the running local cluster.
dev:
	PROFILE="$(PROFILE)" mise exec -- scripts/local/dev.sh

local-down:
	PROFILE="$(PROFILE)" mise exec -- scripts/local/down.sh

local-purge:
	PROFILE="$(PROFILE)" mise exec -- scripts/local/purge.sh

# Піднімає й видаляє живий кластер, тому не входить у test і checks-test.
test-cluster:
	mise exec -- bash tests/cluster/local_test.sh

# Brings the local cluster up, then shows chat, permissions and masking and checks the cluster with scaling.
demo: local
	mise exec -- scripts/local/demo.sh

# Logic of the live sign-in and search step against stub servers.
test-chat-demo:
	python3 -B tests/e2e/chat_demo_test.py

# The part of make demo that needs no cluster: Go, Python and openssl.
test-demo-chat:
	python3 -B tests/chat/demo_test.py

test-demo:
	mise exec -- tests/e2e/demo_test.sh

# Loads a running platform (BASE_URL), so it is not part of test or checks-test; settings are in tests/load/README.md.
test-load:
	mise exec -- tests/load/run.sh

# Offline: workday.js with compressed phases against a local stub; k6 comes from PATH.
test-load-script:
	python3 -B tests/load/workday_test.py

# Loads a running platform (BASE_URL, PROMETHEUS_URL), so it is not part of test or checks-test; see tests/scaling/README.md.
test-scaling:
	mise exec -- k6 run tests/scaling/scale_test.js

# Offline: scale_test.js with short stages against a local stub; k6 comes from PATH.
test-scaling-script:
	python3 -B tests/scaling/scale_script_test.py

# Deletes one pod of the running local cluster under load; COMPONENT and timings are in tests/chaos/README.md.
test-chaos:
	mise exec -- tests/chaos/component_stop_test.sh

# Offline: the same script with a fake kubectl and a fake load.
test-chaos-script:
	python3 -B tests/chaos/component_stop_script_test.py

# Deletes the local cluster and restores it from Git and the S3 copy; settings are in tests/disaster/README.md.
test-disaster:
	mise exec -- tests/disaster/full_test.sh

# Offline: checks of the same script; no live cluster is touched.
test-disaster-script:
	python3 -B tests/disaster/full_script_test.py

# Локальні Git-сховище та реєстр; кластер не потрібен.
test-local-services:
	mise exec -- bash scripts/local/local_services_test.sh

# Smoke-тести вже зібраних образів; типові назви такі самі, як у README образів.
LOCAL_MODEL_IMAGE ?= local-model:dev
DEMO_DATA_IMAGE ?= demo-data:dev
MCP_SERVERS_IMAGE ?= mcp-servers:dev

test-local-model:
	images/local-model/smoke_test.sh "$(LOCAL_MODEL_IMAGE)"

test-demo-data:
	images/demo-data/smoke_test.sh "$(DEMO_DATA_IMAGE)"

test-mcp-servers-image:
	apps/mcp-servers/smoke_test.sh "$(MCP_SERVERS_IMAGE)"

test-policies:
	kyverno test policies --require-tests

test-policy-exceptions:
	python3 -m venv $(NETWORK_VENV)
	$(NETWORK_VENV)/bin/pip install -q --require-hashes -r scripts/ci/requirements.txt
	$(NETWORK_VENV)/bin/python -B policies/pods/tests/exceptions_test.py

test-policy-signatures:
	policies/images/tests/signature_test.sh

# Downloads the chart from qdrant.github.io, so it is a network test.
test-qdrant:
	tests/gitops/qdrant_test.sh

# Качає чарт із kedacore.github.io, тому серед мережевих.
test-keda:
	tests/gitops/keda_test.sh

# Качає чарт з argoproj.github.io, тому серед мережевих.
test-argocd:
	tests/gitops/argocd_test.sh

# Качає чарт із cloudnative-pg.github.io, тому серед мережевих.
test-postgres:
	tests/gitops/postgres_test.sh

# Качає чарт із grafana-community.github.io, тому серед мережевих.
test-loki:
	tests/gitops/loki_test.sh

# Качає чарти з github.com і stakater.github.io, тому серед мережевих.
test-external-secrets:
	tests/gitops/external_secrets_test.sh

# Downloads charts from charts.jetstack.io and helm.cilium.io and CRDs from GitHub, so it is a network test.
test-ingress:
	tests/gitops/ingress_test.sh

# Downloads the chart from langfuse.github.io, so it is a network test.
test-langfuse:
	python3 -m venv $(MONITORING_VENV)
	$(MONITORING_VENV)/bin/pip install -q --require-hashes -r observability/alerts/tests/requirements.txt
	PATH="$(CURDIR)/$(MONITORING_VENV)/bin:$$PATH" tests/observability/langfuse_test.sh

# Downloads the Datadog charts, so it is one of the network tests.
test-datadog:
	bash tests/cluster/datadog_test.sh

GATEWAY_VENV := .local/venv-gateway

# Pulls the pinned CRD charts but must pass in checks-test, so it is not in NETWORK_TESTS.
test-gateway:
	python3 -m venv $(GATEWAY_VENV)
	$(GATEWAY_VENV)/bin/pip install -q --require-hashes -r scripts/ci/requirements.txt -r tests/gateway/requirements.txt
	$(GATEWAY_VENV)/bin/python -B tests/gateway/routing_test.py
	$(GATEWAY_VENV)/bin/python -B tests/gateway/reasoning_mode_test.py
	$(GATEWAY_VENV)/bin/python -B tests/gateway/fallback_test.py
	$(GATEWAY_VENV)/bin/python -B tests/gateway/semantic_cache_test.py
	$(GATEWAY_VENV)/bin/python -B tests/gateway/department_test.py
	$(GATEWAY_VENV)/bin/python -B tests/gateway/demand_test.py
	$(GATEWAY_VENV)/bin/python -B tests/gateway/night_routes_test.py

# Runs the rendered chart in Agent Router standalone mode; needs Docker and openssl.
test-gateway-runtime:
	python3 -m venv $(GATEWAY_VENV)
	$(GATEWAY_VENV)/bin/pip install -q --require-hashes -r scripts/ci/requirements.txt -r tests/gateway/requirements.txt
	$(GATEWAY_VENV)/bin/python -B tests/gateway/runtime_test.py

# Offline: log collector and access log storage; needs helm, kyverno and Docker (004 T006, T010).
test-log-collector:
	python3 -m venv $(GATEWAY_VENV)
	$(GATEWAY_VENV)/bin/pip install -q --require-hashes -r scripts/ci/requirements.txt
	$(GATEWAY_VENV)/bin/python -B tests/observability/log_collector_test.py
	[ "$(AIP_CONTAINER)" != 1 ] || PYTHON=$(CURDIR)/$(GATEWAY_VENV)/bin/python tests/observability/log_collector_live_test.sh

test-access-log:
	python3 -m venv $(GATEWAY_VENV)
	$(GATEWAY_VENV)/bin/pip install -q --require-hashes -r scripts/ci/requirements.txt
	$(GATEWAY_VENV)/bin/python -B tests/gateway/access_log_test.py

# Downloads charts but must pass in checks-test, so it is not in NETWORK_TESTS; AIP_LIVE= keeps the live part off.
DRIFT_VENV := .local/venv-drift

test-drift:
	python3 -m venv $(DRIFT_VENV)
	$(DRIFT_VENV)/bin/pip install -q --require-hashes -r scripts/ci/requirements.txt
	python3 -B tests/gitops/drift_live_test.py
	AIP_LIVE= PATH="$(CURDIR)/$(DRIFT_VENV)/bin:$$PATH" tests/gitops/drift_test.sh

# Offline: the backup scripts against a directory in place of S3; needs gpg.
test-netbird-backup:
	bash tests/backup/netbird_backup_test.sh

# Offline: copies of every kind restored with the runbook commands; needs PostgreSQL server binaries. AIP_LIVE=1: see the script.
test-restore:
	bash tests/backup/restore_test.sh

# Offline: retention periods of backup copies; needs helm. AIP_CONTAINER=1 adds container checks.
test-retention:
	bash tests/backup/retention_test.sh

NETWORK_VENV := .local/venv-network

# Offline checks of the default deny; the live directions are 003 T016.
test-network:
	python3 -m venv $(NETWORK_VENV)
	$(NETWORK_VENV)/bin/pip install -q --require-hashes -r scripts/ci/requirements.txt
	$(NETWORK_VENV)/bin/python -B tests/network/default_deny_test.py

SCALING_NETWORK_VENV := .local/venv-scaling-network

# Offline directions of the scaling services (006 T005); the model policy needs helm, live probes need AIP_LIVE=1.
test-scaling-network:
	python3 -m venv $(SCALING_NETWORK_VENV)
	$(SCALING_NETWORK_VENV)/bin/pip install -q --require-hashes -r scripts/ci/requirements.txt
	AIP_LIVE= PATH="$(CURDIR)/$(SCALING_NETWORK_VENV)/bin:$$PATH" bash tests/network/scaling_test.sh

AUDIT_ARCHIVE_VENV := .local/venv-audit-archive

# Daily archive job of the action log (007 T050); needs helm.
test-audit-archive:
	python3 -m venv $(AUDIT_ARCHIVE_VENV)
	$(AUDIT_ARCHIVE_VENV)/bin/pip install -q --require-hashes -r scripts/ci/requirements.txt
	$(AUDIT_ARCHIVE_VENV)/bin/python -B tests/backup/audit_archive_test.py

ACCESS_VENV := .local/venv-access

test-agent-access:
	python3 -m venv $(ACCESS_VENV)
	$(ACCESS_VENV)/bin/pip install -q --require-hashes -r observability/alerts/tests/requirements.txt
	$(ACCESS_VENV)/bin/python -B tests/access/agent_role_test.py

test-admin-rights:
	python3 -m venv $(ACCESS_VENV)
	$(ACCESS_VENV)/bin/pip install -q --require-hashes -r observability/alerts/tests/requirements.txt
	$(ACCESS_VENV)/bin/python -B tests/access/admin_rights_test.py

test-admin-runbook:
	python3 -B tests/access/admin_runbook_test.py

# Offline: docs/threat-model.md names only existing paths and targets.
test-threat-model:
	python3 -B tests/access/threat_model_test.py

test-priorities:
	python3 -m venv $(ACCESS_VENV)
	$(ACCESS_VENV)/bin/pip install -q --require-hashes -r observability/alerts/tests/requirements.txt
	$(ACCESS_VENV)/bin/python -B tests/scaling/priorities_test.py

test-alert-routing:
	python3 -m venv $(ACCESS_VENV)
	$(ACCESS_VENV)/bin/pip install -q --require-hashes -r observability/alerts/tests/requirements.txt
	$(ACCESS_VENV)/bin/python -B tests/observability/alertmanager_routing_test.py

test-loki-scrape:
	python3 -m venv $(ACCESS_VENV)
	$(ACCESS_VENV)/bin/pip install -q --require-hashes -r observability/alerts/tests/requirements.txt
	$(ACCESS_VENV)/bin/python -B tests/observability/loki_scrape_test.py

# Downloads the chart and amtool from github.com, so it is a network test.
test-alertmanager:
	python3 -m venv $(MONITORING_VENV)
	$(MONITORING_VENV)/bin/pip install -q --require-hashes -r observability/alerts/tests/requirements.txt
	PATH="$(CURDIR)/$(MONITORING_VENV)/bin:$$PATH" tests/observability/alertmanager_test.sh

# Downloads the chart from helm.ngc.nvidia.com, so it is a network test.
test-gpu-operator:
	python3 -m venv $(MONITORING_VENV)
	$(MONITORING_VENV)/bin/pip install -q --require-hashes -r observability/alerts/tests/requirements.txt
	PATH="$(CURDIR)/$(MONITORING_VENV)/bin:$$PATH" tests/gitops/gpu_operator_test.sh

# Downloads the OpenBao chart from github.com; AIP_CONTAINER=1 and AIP_LIVE=1 add container and cluster checks.
test-secrets:
	tests/secrets/unseal_test.sh

# Скрипти викликають python3 з PATH і потребують PyYAML, тому попереду стоїть venv.
MONITORING_VENV := .local/venv-monitoring

# Качають чарти та схеми Kubernetes, тому серед мережевих.
test-prometheus:
	python3 -m venv $(MONITORING_VENV)
	$(MONITORING_VENV)/bin/pip install -q --require-hashes -r observability/alerts/tests/requirements.txt
	PATH="$(CURDIR)/$(MONITORING_VENV)/bin:$$PATH" tests/observability/prometheus_test.sh

test-grafana:
	python3 -m venv $(MONITORING_VENV)
	$(MONITORING_VENV)/bin/pip install -q --require-hashes -r observability/alerts/tests/requirements.txt
	PATH="$(CURDIR)/$(MONITORING_VENV)/bin:$$PATH" tests/observability/grafana_test.sh

test-fake-gpu:
	python3 -m venv $(ACCESS_VENV)
	$(ACCESS_VENV)/bin/pip install -q --require-hashes -r observability/alerts/tests/requirements.txt
	$(ACCESS_VENV)/bin/python -B tests/gitops/fake_gpu_test.py

test-serving-network:
	python3 -m venv $(ACCESS_VENV)
	$(ACCESS_VENV)/bin/pip install -q --require-hashes -r observability/alerts/tests/requirements.txt
	PATH="$(CURDIR)/$(ACCESS_VENV)/bin:$$PATH" tests/network/serving_test.sh

test-assistants-network:
	python3 -m venv $(ACCESS_VENV)
	$(ACCESS_VENV)/bin/pip install -q --require-hashes -r observability/alerts/tests/requirements.txt
	PATH="$(CURDIR)/$(ACCESS_VENV)/bin:$$PATH" tests/network/assistants_test.sh

test-gpu-sharing:
	python3 -m venv $(ACCESS_VENV)
	$(ACCESS_VENV)/bin/pip install -q --require-hashes -r observability/alerts/tests/requirements.txt
	PATH="$(CURDIR)/$(ACCESS_VENV)/bin:$$PATH" tests/serving/gpu_sharing_test.sh

test-autoscaler:
	go -C apps/nebius-autoscaler vet ./...
	out="$$(gofmt -l apps/nebius-autoscaler)" && if [ -n "$$out" ]; then echo "gofmt: unformatted files:"; echo "$$out"; exit 1; fi
	go -C apps/nebius-autoscaler test -race ./...

test-agent-token:
	go -C apps/agent/token vet ./...
	out="$$(gofmt -l apps/agent/token)" && if [ -n "$$out" ]; then echo "gofmt: unformatted files:"; echo "$$out"; exit 1; fi
	go -C apps/agent/token test -race ./...

TRACE_VENV := .local/venv-trace

# The chart render part is skipped when helm is not installed.
test-trace:
	python3 -m venv $(TRACE_VENV)
	$(TRACE_VENV)/bin/pip install -q --require-hashes -r scripts/ci/requirements.txt
	$(TRACE_VENV)/bin/python -B tests/release/trace_test.py

MODELS_VENV := .local/venv-models
QUALITY_VENV := .local/venv-quality
SCHEDULE_VENV := .local/venv-schedule
NIGHT_SHIFT_VENV := .local/venv-night-shift
ALERTS_VENV := .local/venv-alerts
RELEASE_VENV := .local/venv-release

BACKUP_VENV := .local/venv-backup

# Offline after the hashed install: helm renders local charts, kyverno applies the policies.
test-postgres-backup:
	python3 -m venv $(BACKUP_VENV)
	$(BACKUP_VENV)/bin/pip install -q --require-hashes -r scripts/ci/requirements.txt
	$(BACKUP_VENV)/bin/python -B tests/gitops/postgres_backup_test.py

test-openbao-backup:
	python3 -m venv $(BACKUP_VENV)
	$(BACKUP_VENV)/bin/pip install -q --require-hashes -r scripts/ci/requirements.txt
	$(BACKUP_VENV)/bin/python -B tests/gitops/openbao_backup_test.py

# Залежності ставляться з PyPI лише за хешами.
test-models:
	python3 -m venv $(MODELS_VENV)
	$(MODELS_VENV)/bin/pip install -q --require-hashes -r serving/catalog/tests/requirements.txt
	$(MODELS_VENV)/bin/python -B serving/catalog/tests/catalog_test.py
	$(MODELS_VENV)/bin/python -B serving/catalog/tests/chart_test.py
	$(MODELS_VENV)/bin/python -B serving/catalog/tests/prices_test.py
	$(MODELS_VENV)/bin/python -B serving/catalog/tests/gpu_budget_test.py
	$(MODELS_VENV)/bin/python -B tests/serving/gpu_types_test.py
	$(MODELS_VENV)/bin/python -B scripts/checks/gpu-budget.py
	$(MODELS_VENV)/bin/python -B serving/catalog/tests/workflow_test.py
	$(MODELS_VENV)/bin/python -B serving/weights/fetch_test.py
	$(MODELS_VENV)/bin/python -B serving/weights/job_test.py

test-quality:
	python3 -m venv $(QUALITY_VENV)
	$(QUALITY_VENV)/bin/pip install -q --require-hashes -r tests/quality/requirements.txt
	$(QUALITY_VENV)/bin/python -B tests/quality/result_schema_test.py
	$(QUALITY_VENV)/bin/python -B tests/quality/grading_test.py
	$(QUALITY_VENV)/bin/python -B tests/quality/judge_test.py
	$(QUALITY_VENV)/bin/python -B tests/quality/sets_test.py
	$(QUALITY_VENV)/bin/python -B tests/quality/calibrate_test.py
	$(QUALITY_VENV)/bin/python -B tests/quality/retrieval_test.py

test-release:
	python3 -m venv $(RELEASE_VENV)
	$(RELEASE_VENV)/bin/pip install -q --require-hashes -r serving/catalog/tests/requirements.txt
	$(RELEASE_VENV)/bin/python -B tests/release/fixtures_test.py
	$(RELEASE_VENV)/bin/python -B scripts/models/compare_test.py
	$(RELEASE_VENV)/bin/python -B tests/quality/run_test.py
	$(RELEASE_VENV)/bin/python -B tests/release/premerge_test.py
	$(RELEASE_VENV)/bin/python -B tests/release/admission_test.py

# Needs helm; the split is computed from the rendered routes, not from live traffic.
test-canary:
	python3 -m venv $(RELEASE_VENV)
	$(RELEASE_VENV)/bin/pip install -q --require-hashes -r serving/catalog/tests/requirements.txt
	$(RELEASE_VENV)/bin/python -B tests/release/canary_test.py
	$(RELEASE_VENV)/bin/python -B tests/release/rollback_test.py

# Offline policy checks; AIP_LIVE=1 adds probes on a live cluster.
test-release-network:
	python3 -m venv $(RELEASE_VENV)
	$(RELEASE_VENV)/bin/pip install -q --require-hashes -r serving/catalog/tests/requirements.txt
	PATH="$(CURDIR)/$(RELEASE_VENV)/bin:$$PATH" AIP_LIVE= tests/network/release_test.sh

test-schedule:
	python3 -m venv $(SCHEDULE_VENV)
	$(SCHEDULE_VENV)/bin/pip install -q --require-hashes -r serving/catalog/tests/requirements.txt
	$(SCHEDULE_VENV)/bin/python -B tests/scaling/schedule_test.py

# Downloads the chart from GitHub releases; AIP_LIVE=1 adds KWOK checks on the local cluster.
test-nodes:
	tests/scaling/nodes_test.sh

# Needs helm on PATH.
test-night-shift:
	python3 -m venv $(NIGHT_SHIFT_VENV)
	$(NIGHT_SHIFT_VENV)/bin/pip install -q --require-hashes -r serving/catalog/tests/requirements.txt
	$(NIGHT_SHIFT_VENV)/bin/python -B tests/scaling/night_shift_test.py

# promtool бере з PATH.
test-alerts:
	python3 -m venv $(ALERTS_VENV)
	$(ALERTS_VENV)/bin/pip install -q --require-hashes -r observability/alerts/tests/requirements.txt
	$(ALERTS_VENV)/bin/python -B observability/alerts/tests/alerts_test.py
	$(ALERTS_VENV)/bin/python -B observability/slo/slo_test.py

test-indexer:
	go -C apps/indexer vet -tags postgres ./...
	out="$$(gofmt -l apps/indexer)" && if [ -n "$$out" ]; then echo "gofmt: unformatted files:"; echo "$$out"; exit 1; fi
	go -C apps/indexer test -race ./...

# Same major version as platform/data/postgres; the image has no entrypoint, so the server is started by hand.
INDEXER_TEST_POSTGRES := ghcr.io/cloudnative-pg/postgresql:19.0-standard-trixie@sha256:d4d779d419b39affea1877ef054e387c2738eef11e22d87ef8f0658b9fa48cf0

# Stops only the container it started; --rm then discards it.
test-indexer-postgres:
	set -eu; \
	id=$$(docker run -d --rm -p 127.0.0.1::5432 $(INDEXER_TEST_POSTGRES) \
		bash -c 'initdb -D /tmp/db -U postgres -A trust --encoding=UTF8 --locale=C && echo "host all all all trust" >> /tmp/db/pg_hba.conf && exec postgres -D /tmp/db -h "*" -k /tmp'); \
	trap 'docker stop "$$id" >/dev/null' EXIT; \
	n=0; until docker exec "$$id" pg_isready -q -h 127.0.0.1; do \
		n=$$((n+1)); [ $$n -lt 60 ] || { docker logs "$$id"; exit 1; }; sleep 1; \
	done; \
	port=$$(docker port "$$id" 5432/tcp | sed -n '1s/.*://p'); \
	INDEXER_TEST_DATABASE_URL="postgres://postgres@127.0.0.1:$$port/postgres?sslmode=disable" \
		go -C apps/indexer test -race -count=1 -p 1 -tags postgres ./internal/queue/ ./internal/pipeline/

# Same image as platform/data/qdrant.
SEARCH_TEST_QDRANT := docker.io/qdrant/qdrant:v1.21.0-unprivileged@sha256:fb311b3c104360680119824dd722ba596c89a9bea94abb05bbad6f00aaa261da

# The indexer writes with the write key and search reads with the read-only one; stops only the container it started.
# The keys are fixed test values of a throwaway container on 127.0.0.1.
test-search-qdrant: export QDRANT_TEST_WRITE_KEY := local-test-write
test-search-qdrant: export QDRANT_TEST_READ_KEY := local-test-read
test-search-qdrant:
	set -eu; \
	id=$$(docker run -d --rm -p 127.0.0.1::6333 -e QDRANT__SERVICE__API_KEY="$$QDRANT_TEST_WRITE_KEY" \
		-e QDRANT__SERVICE__READ_ONLY_API_KEY="$$QDRANT_TEST_READ_KEY" $(SEARCH_TEST_QDRANT)); \
	trap 'docker stop "$$id" >/dev/null' EXIT; \
	port=$$(docker port "$$id" 6333/tcp | sed -n '1s/.*://p'); \
	n=0; until curl -sf "http://127.0.0.1:$$port/readyz" >/dev/null; do \
		n=$$((n+1)); [ $$n -lt 60 ] || { docker logs "$$id"; exit 1; }; sleep 1; \
	done; \
	QDRANT_TEST_URL="http://127.0.0.1:$$port" go -C apps/indexer test -count=1 -tags qdrant -run LiveQdrant ./internal/index/; \
	QDRANT_TEST_URL="http://127.0.0.1:$$port" go -C apps/mcp-servers test -count=1 -tags qdrant -run LiveQdrant ./internal/search/

NEO4J_VENV := .local/venv-neo4j

# Offline after the hashed install: the manifests are plain YAML, kyverno applies the policies.
test-neo4j:
	python3 -m venv $(NEO4J_VENV)
	$(NEO4J_VENV)/bin/pip install -q --require-hashes -r scripts/ci/requirements.txt
	$(NEO4J_VENV)/bin/python -B tests/gitops/neo4j_test.py

# Same image as platform/data/neo4j.
NEO4J_TEST_IMAGE := docker.io/library/neo4j:5.26.35-community@sha256:1d8d184679210c332c1ce719bc6b4d17dbed03ee80c419d0c10296fe6ecf3fd5

# Builds the graph with the indexer and reads it through the graph server; stops only what it started.
test-graph:
	NEO4J_TEST_IMAGE="$(NEO4J_TEST_IMAGE)" python3 -B tests/knowledge/graph_test.py

test-knowledge: test-leaks test-graph

CHAT_VENV := .local/venv-chat

# Offline after the hashed install: helm renders the local charts, kyverno applies the policies.
test-chat-config:
	python3 -m venv $(CHAT_VENV)
	$(CHAT_VENV)/bin/pip install -q --require-hashes -r scripts/ci/requirements.txt
	$(CHAT_VENV)/bin/python -B tests/chat/config_test.py

# Offline checks of login, assistants and file limits; AIP_LIVE=1 adds cases against a running chat (tests/chat/chat_test.py).
test-chat:
	python3 -m venv $(CHAT_VENV)
	$(CHAT_VENV)/bin/pip install -q --require-hashes -r scripts/ci/requirements.txt
	$(CHAT_VENV)/bin/python -B tests/chat/chat_test.py

test-restore-mongo:
	python3 -m venv $(CHAT_VENV)
	$(CHAT_VENV)/bin/pip install -q --require-hashes -r scripts/ci/requirements.txt
	PYTHON="$(CHAT_VENV)/bin/python" tests/backup/restore_mongo_test.sh

FILE_LIMITS_VENV := .local/venv-file-limits

# Runs the filter in the Envoy image of apps/gateway.
test-gateway-file-limits:
	python3 -m venv $(FILE_LIMITS_VENV)
	$(FILE_LIMITS_VENV)/bin/pip install -q --require-hashes -r scripts/ci/requirements.txt
	$(FILE_LIMITS_VENV)/bin/python -B tests/gateway/file_limits_test.py

UNIQUE_KEYS_VENV := .local/venv-unique-keys

# Runs the repeated key filter in the Envoy image of apps/gateway.
test-gateway-unique-keys:
	python3 -m venv $(UNIQUE_KEYS_VENV)
	$(UNIQUE_KEYS_VENV)/bin/pip install -q --require-hashes -r scripts/ci/requirements.txt
	$(UNIQUE_KEYS_VENV)/bin/python -B tests/gateway/unique_keys_test.py

test-mcp-servers:
	go -C apps/mcp-servers vet ./...
	out="$$(gofmt -l apps/mcp-servers)" && if [ -n "$$out" ]; then echo "gofmt: unformatted files:"; echo "$$out"; exit 1; fi
	go -C apps/mcp-servers test -race ./...

# AIP_CONTAINER=1 adds PostgreSQL in Docker, the collector and the archive job.
test-agent-audit:
	python3 -B tests/agent/audit_test.py

AGENT_VENV := .local/venv-agent

# AIP_CONTAINER=1 adds the agent container with OpenCode in Docker.
test-agent:
	python3 -m venv $(AGENT_VENV)
	$(AGENT_VENV)/bin/pip install -q --require-hashes -r observability/alerts/tests/requirements.txt
	$(AGENT_VENV)/bin/python -B tests/agent/safety_test.py
	node --test tests/agent/loop_test.ts

# Offline: real servers against fakes; needs Go and openssl. index_test.py runs only with INDEXER_TEST_DATABASE_URL.
test-leaks:
	python3 -B tests/knowledge/leak_test.py
	python3 -B tests/knowledge/index_test.py

# Builds the actions server and drives its drafts and confirmations against the imitations.
test-actions:
	python3 -B tests/chat/actions_test.py

# Кеш провайдерів спільний для модулів і лежить у .local/, поза Git.
TF_PLUGIN_CACHE_DIR ?= $(CURDIR)/.local/tofu-plugins

test-infra: export TF_PLUGIN_CACHE_DIR := $(TF_PLUGIN_CACHE_DIR)
test-infra:
	mkdir -p "$$TF_PLUGIN_CACHE_DIR"
	tofu fmt -check -recursive infra
	set -eu; for module in infra/modules/*/; do \
		ls "$$module"tests/*.tftest.hcl >/dev/null; \
		tofu -chdir="$$module" init -backend=false -input=false -lockfile=readonly -no-color; \
		tofu -chdir="$$module" validate -no-color; \
		tofu -chdir="$$module" test -no-color; \
	done

# The local services root; the module itself is covered by test-infra.
test-infra-keycloak: export TF_PLUGIN_CACHE_DIR := $(TF_PLUGIN_CACHE_DIR)
test-infra-keycloak:
	mkdir -p "$$TF_PLUGIN_CACHE_DIR"
	tofu -chdir=infra/envs/local/services init -backend=false -input=false -lockfile=readonly -no-color
	tofu -chdir=infra/envs/local/services validate -no-color
	tofu -chdir=infra/envs/local/services test -no-color

test-infra-policy: export TF_PLUGIN_CACHE_DIR := $(TF_PLUGIN_CACHE_DIR)
test-infra-policy:
	python3 scripts/checks/infra_policy_test.py
	python3 scripts/checks/infra_policy.py

test-infra-envs: export TF_PLUGIN_CACHE_DIR := $(TF_PLUGIN_CACHE_DIR)
test-infra-envs:
	./tests/cluster/infra_envs_test.sh

# Plan, apply and drift pipelines on a local encrypted state, without cloud; runs in infra.yml.
test-infra-apply:
	tests/ci/infra_apply_test.sh

# The local apply script of the prod states with a stub OpenTofu; runs in infra.yml.
test-infra-timed-apply:
	tests/cluster/infra_timed_apply_test.sh

test-talos-prod:
	./tests/cluster/talos_prod_test.sh

test-storage-prod:
	./tests/cluster/storage_prod_test.sh

infra-test: $(INFRA_TESTS)

PROFILES_VENV := .local/venv-profiles

# Offline after the hashed install: the application sets of all profiles.
test-profiles:
	python3 -m venv $(PROFILES_VENV)
	$(PROFILES_VENV)/bin/pip install -q --require-hashes -r scripts/ci/requirements.txt
	$(PROFILES_VENV)/bin/python -B tests/gitops/profiles_test.py

# Temporary registry, signature and key check; needs Docker, cosign and the network.
test-image-sign:
	tests/ci/image_sh_test.sh

# Exceptions of each profile with really signed images; needs Docker, cosign, kyverno and the network.
test-policy-profiles:
	python3 -m venv $(PROFILES_VENV)
	$(PROFILES_VENV)/bin/pip install -q --require-hashes -r scripts/ci/requirements.txt
	PATH="$(CURDIR)/$(PROFILES_VENV)/bin:$$PATH" policies/images/tests/profile_test.sh

DEPLOY_VENV := .local/venv-deploy

# Offline after the hashed install: deploy.sh on a copy of the repository with stub cluster tools.
test-deploy:
	python3 -m venv $(DEPLOY_VENV)
	$(DEPLOY_VENV)/bin/pip install -q --require-hashes -r scripts/ci/requirements.txt
	$(DEPLOY_VENV)/bin/python -B tests/ci/deploy_test.py

# Offline: dev.sh with stub registry, cluster and signing tools.
test-dev:
	python3 -B tests/ci/dev_test.py

# Offline with helm; AIP_LIVE=1 and KUBECONFIG measure the rollback on the local cluster.
test-rollback:
	python3 -B tests/gitops/rollback_stub_test.py
	tests/gitops/rollback_test.sh

# Offline: renovate.json covers every pinned chart, image and provider.
.PHONY: renovate-validate
test-renovate:
	python3 -B tests/ci/renovate_test.py

# Needs the npm registry, so it is not part of make test. Node comes from mise.toml.
RENOVATE_VERSION := 45.57.0

renovate-validate:
	npm_config_cache="$(CURDIR)/.local/npm-cache" mise exec node -- npx --yes --package renovate@$(RENOVATE_VERSION) -- renovate-config-validator --strict

# Recorded GitHub responses, no network.
test-dora:
	python3 -B scripts/reports/dora_test.py

COST_VENV := .local/venv-cost

# Offline: alert rules (test-alerts), cost report and no-blocking check (009 US3); AIP_LIVE= keeps the live chat request off.
test-cost: test-alerts
	python3 -m venv $(COST_VENV)
	$(COST_VENV)/bin/pip install -q --require-hashes -r observability/alerts/tests/requirements.txt
	$(COST_VENV)/bin/python -B scripts/reports/cost_test.py
	AIP_LIVE= $(COST_VENV)/bin/python -B tests/cost/no_block_test.py

# Reads the GitHub API; GITHUB_TOKEN raises the rate limit.
DORA_REPO ?= whoisqen/ai-platform
.PHONY: dora-report

dora-report:
	python3 -B scripts/reports/dora.py --repo "$(DORA_REPO)"

MONITORING_NETWORK_VENV := .local/venv-monitoring-network

# Offline after the hashed install; the live check of the same directions needs a cluster.
test-network-monitoring:
	python3 -m venv $(MONITORING_NETWORK_VENV)
	$(MONITORING_NETWORK_VENV)/bin/pip install -q --require-hashes -r scripts/ci/requirements.txt
	PATH="$(CURDIR)/$(MONITORING_NETWORK_VENV)/bin:$$PATH" tests/network/monitoring_test.sh

NO_PROMPTS_VENV := .local/venv-no-prompts

# The live case is skipped without AIP_LIVE=1.
test-no-prompts:
	python3 -m venv $(NO_PROMPTS_VENV)
	$(NO_PROMPTS_VENV)/bin/pip install -q --require-hashes -r scripts/ci/requirements.txt
	$(NO_PROMPTS_VENV)/bin/python -B tests/observability/no_prompts_test.py

# Needs promtool on PATH; AIP_LIVE=1 adds the panel queries against Prometheus of the demo cluster.
test-gateway-dashboard:
	tests/observability/gateway_dashboard_test.sh

# Needs kyverno on PATH; AIP_LIVE=1 adds probes from test pods on the local cluster.
test-network-policies:
	python3 -m venv $(NETWORK_VENV)
	$(NETWORK_VENV)/bin/pip install -q --require-hashes -r scripts/ci/requirements.txt
	PATH="$(CURDIR)/$(NETWORK_VENV)/bin:$$PATH" tests/network/policies_test.sh

# Offline; AIP_LIVE=1 logs in to the local cluster with KUBECONFIG and TALOSCONFIG.
test-admin-access:
	tests/access/admin_access_test.sh

# Offline: restore-check.sh with stub tools and the weekly workflow; the restore itself is 004 T018.
test-restore-check:
	bash tests/ci/restore_check_test.sh
