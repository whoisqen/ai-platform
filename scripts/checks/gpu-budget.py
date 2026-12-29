#!/usr/bin/env python3
"""Checks that the memory of catalog models on one card does not exceed the limit (005 SC-006)."""

import importlib.util
import math
import pathlib
import sys

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
LIMIT_GIB = 90
# the card is time-sliced only on this pool; in others a pod takes whole cards
SHARED = "shared"

# reading and schema are the same as in the catalog check
_spec = importlib.util.spec_from_file_location(
    "catalog_test", ROOT / "serving" / "catalog" / "tests" / "catalog_test.py"
)
catalog_test = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(catalog_test)


def over(memory):
    # negated so that .nan does not pass the comparison
    return not round(math.fsum(memory), 6) <= LIMIT_GIB


def check(profile, records):
    """Returns violations of one profile; each model counts once, replicas do not multiply."""
    found, shared = [], []
    for stem, record in records.items():
        errors = catalog_test.schema_errors(record)
        if errors:
            found += [f"{profile}/{stem}: {error}" for error in errors]
            continue
        # without gpu the chart does not request a card
        if "gpu" not in record:
            continue
        # memoryGiB is set per card, so gpu.count is ignored
        memory = record["gpu"]["memoryGiB"]
        if record["pool"] == SHARED:
            shared.append(memory)
        elif over([memory]):
            found.append(f"{profile}/{record['pool']}: {stem} {memory:g} ГіБ, межа {LIMIT_GIB}")
    if over(shared):
        found.append(f"{profile}/{SHARED}: {math.fsum(shared):g} ГіБ на картці, межа {LIMIT_GIB}")
    return found


def main(catalog):
    found, count = [], 0
    try:
        if not catalog.is_dir():
            raise ValueError(f"немає каталогу {catalog}")
        for profile in catalog_test.PROFILES:
            # a profile directory appears together with its first record
            records = catalog_test.read_profile(catalog / profile)
            count += len(records)
            found += check(profile, records)
    except (OSError, ValueError, yaml.YAMLError) as error:
        print(f"Пам'ять моделей: перевірку не виконано: {error}")
        return 1
    for violation in found:
        print(violation)
    print(f"Пам'ять моделей: записів {count}, порушень {len(found)}")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(pathlib.Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "serving" / "catalog"))
