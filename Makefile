# Єдина точка запуску команд.
# Кожна ціль test-<назва> (малі літери, цифри, дефіс) автоматично входить до make test.
TEST_TARGETS := $(sort $(shell sed -n 's/^\(test-[a-z0-9-]*\):.*/\1/p' $(MAKEFILE_LIST)))

.PHONY: test $(TEST_TARGETS)

test: $(TEST_TARGETS)

test-structure:
	python3 scripts/checks/structure_test.py
	python3 scripts/checks/structure.py
