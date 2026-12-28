# Єдина точка запуску команд: кожна ціль test-<назва> автоматично входить до make test.
# Винятки запускають окремо: IMAGE_TESTS потребують Docker і готових образів, CLUSTER_TESTS піднімають живий кластер.
TEST_TARGETS := $(sort $(shell sed -n 's/^\(test-[a-z0-9-]*\):.*/\1/p' $(MAKEFILE_LIST)))

.PHONY: test checks-test infra-test doctor local local-down local-purge $(TEST_TARGETS)

IMAGE_TESTS := test-images test-local-model test-demo-data
CLUSTER_TESTS := test-cluster

# Цілі test-infra* виконує infra.yml, решту checks.yml.
INFRA_TESTS := $(filter test-infra%,$(TEST_TARGETS))

test: $(filter-out $(IMAGE_TESTS) $(CLUSTER_TESTS),$(TEST_TARGETS))

checks-test: $(filter-out $(IMAGE_TESTS) $(CLUSTER_TESTS) $(INFRA_TESTS),$(TEST_TARGETS))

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

PROFILE ?= local

doctor:
	@command -v mise >/dev/null || { echo "make doctor: mise is not installed or not on PATH" >&2; exit 1; }
	PROFILE="$(PROFILE)" mise exec -- scripts/local/doctor.sh

local: doctor
	PROFILE="$(PROFILE)" mise exec -- scripts/local/up.sh

local-down:
	PROFILE="$(PROFILE)" mise exec -- scripts/local/down.sh

local-purge:
	PROFILE="$(PROFILE)" mise exec -- scripts/local/purge.sh

# Піднімає й видаляє живий кластер, тому не входить у test і checks-test.
test-cluster:
	mise exec -- bash tests/cluster/local_test.sh

# Smoke-тести вже зібраних образів; типові назви такі самі, як у README образів.
LOCAL_MODEL_IMAGE ?= local-model:dev
DEMO_DATA_IMAGE ?= demo-data:dev

test-local-model:
	images/local-model/smoke_test.sh "$(LOCAL_MODEL_IMAGE)"

test-demo-data:
	images/demo-data/smoke_test.sh "$(DEMO_DATA_IMAGE)"

test-autoscaler:
	go -C apps/nebius-autoscaler vet ./...
	out="$$(gofmt -l apps/nebius-autoscaler)" && if [ -n "$$out" ]; then echo "gofmt: unformatted files:"; echo "$$out"; exit 1; fi
	go -C apps/nebius-autoscaler test -race ./...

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

test-infra-policy: export TF_PLUGIN_CACHE_DIR := $(TF_PLUGIN_CACHE_DIR)
test-infra-policy:
	python3 scripts/checks/infra_policy_test.py
	python3 scripts/checks/infra_policy.py

test-infra-envs: export TF_PLUGIN_CACHE_DIR := $(TF_PLUGIN_CACHE_DIR)
test-infra-envs:
	./tests/cluster/infra_envs_test.sh

test-talos-prod:
	./tests/cluster/talos_prod_test.sh

test-storage-prod:
	./tests/cluster/storage_prod_test.sh

infra-test: $(INFRA_TESTS)
