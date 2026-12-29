#!/usr/bin/env python3
"""Перевіряє каталог моделей за schema.json і правилами між полями та записами."""

import copy
import json
import pathlib
import tempfile
import unittest

import jsonschema
import yaml

TESTS = pathlib.Path(__file__).resolve().parent
CATALOG = TESTS.parent
PROFILES = ("local", "prod")
# запис поза каталогами профілів обійшов би всі перевірки
ENTRIES = {*PROFILES, "tests", "schema.json", "licenses.yaml", "gpu-types.yaml"}


class UniqueKeyLoader(yaml.SafeLoader):
    """SafeLoader, що не дає повторному ключу мовчки замінити значення."""

    def construct_mapping(self, node, deep=False):
        keys = [self.construct_object(key, deep=deep) for key, _ in node.value]
        if len(keys) != len({str(key) for key in keys}):
            raise yaml.constructor.ConstructorError(
                None, None, "повторний ключ", node.start_mark
            )
        return super().construct_mapping(node, deep=deep)


def load(path):
    return yaml.load(path.read_text(encoding="utf-8"), Loader=UniqueKeyLoader)


SCHEMA = json.loads((CATALOG / "schema.json").read_text(encoding="utf-8"))
VALIDATOR = jsonschema.Draft202012Validator(SCHEMA)


def schema_errors(record):
    return sorted(
        f"{error.json_path} {error.validator}"
        for error in VALIDATOR.iter_errors(record)
    )


def check(records, licenses):
    """Повертає порушення набору одного профілю: {назва файлу без .yaml: запис}."""
    found = [
        f"{stem}: {error}"
        for stem, record in records.items()
        for error in schema_errors(record)
    ]
    if found:
        return found
    for stem, record in records.items():
        context, replicas = record["context"], record["replicas"]
        if record["name"] != stem:
            found.append(f"{stem}: name не збігається з назвою файлу")
        if record["license"] not in licenses:
            found.append(f"{stem}: license не зі списку")
        for field in ("output", "compactAt"):
            if field in context and context[field] >= context["window"]:
                found.append(f"{stem}: context.{field} не менше за window")
        if replicas["min"] > replicas["max"]:
            found.append(f"{stem}: replicas.min більше за max")
        fallback = record.get("fallback")
        if fallback == record["name"]:
            found.append(f"{stem}: fallback вказує на себе")
        elif fallback and fallback not in {r["name"] for r in records.values()}:
            found.append(f"{stem}: fallback без запису")
    return found


def read_profile(directory):
    # файл з іншим розширенням інакше обійшов би всі перевірки
    other = [path.name for path in directory.glob("*") if path.suffix != ".yaml"]
    if other:
        raise ValueError(f"{directory}: очікуються лише .yaml, знайдено {other}")
    return {path.stem: load(path) for path in sorted(directory.glob("*.yaml"))}


def load_licenses(catalog):
    path = catalog / "licenses.yaml"
    # без затвердженого списку кожен справжній запис відхиляється
    if not path.exists():
        return set()
    licenses = load(path)
    if not isinstance(licenses, list) or not all(isinstance(item, str) for item in licenses):
        raise ValueError(f"{path}: очікується список ідентифікаторів SPDX")
    return set(licenses)


def stray_entries(catalog):
    return sorted(path.name for path in catalog.iterdir() if path.name not in ENTRIES)


class SchemaTest(unittest.TestCase):
    def setUp(self):
        self.valid = read_profile(TESTS / "valid")
        self.licenses = set(load(TESTS / "licenses.yaml"))

    def test_schema_is_valid_draft_2020_12(self):
        jsonschema.Draft202012Validator.check_schema(SCHEMA)

    def test_valid_examples_pass(self):
        self.assertEqual(check(self.valid, self.licenses), [])

    def test_invalid_examples_fail_for_the_named_reason(self):
        for case in load(TESTS / "invalid.yaml"):
            with self.subTest(case=case["case"]):
                record = copy.deepcopy(self.valid["example-chat"])
                record.update(case.get("set", {}))
                if "drop" in case:
                    del record[case["drop"]]
                self.assertEqual(schema_errors(record), [case["expect"]])


class CrossRuleTest(unittest.TestCase):
    def setUp(self):
        self.records = read_profile(TESTS / "valid")
        self.licenses = set(load(TESTS / "licenses.yaml"))
        self.chat = self.records["example-chat"]

    def assert_violation(self, message):
        self.assertEqual(check(self.records, self.licenses), [message])

    def test_license_not_in_list(self):
        self.chat["license"] = "Other-1.0"
        self.assert_violation("example-chat: license не зі списку")

    def test_output_not_below_window(self):
        self.chat["context"]["output"] = self.chat["context"]["window"]
        self.assert_violation("example-chat: context.output не менше за window")

    def test_compact_at_not_below_window(self):
        self.chat["context"]["compactAt"] = self.chat["context"]["window"]
        self.assert_violation("example-chat: context.compactAt не менше за window")

    def test_min_replicas_above_max(self):
        self.chat["replicas"] = {"min": 2, "max": 1}
        self.assert_violation("example-chat: replicas.min більше за max")

    def test_fallback_to_itself(self):
        self.chat["fallback"] = "example-chat"
        self.assert_violation("example-chat: fallback вказує на себе")

    def test_fallback_to_missing_record(self):
        self.chat["fallback"] = "example-none"
        self.assert_violation("example-chat: fallback без запису")

    def test_mutual_fallback_is_allowed(self):
        self.records["example-embed"]["fallback"] = "example-chat"
        self.assertEqual(check(self.records, self.licenses), [])

    def test_duplicate_name(self):
        self.records["example-copy"] = copy.deepcopy(self.chat)
        self.assert_violation("example-copy: name не збігається з назвою файлу")

    def test_duplicate_yaml_key_is_rejected(self):
        with self.assertRaises(yaml.YAMLError):
            yaml.load("license: a\nlicense: b\n", Loader=UniqueKeyLoader)


class ProfileFilesTest(unittest.TestCase):
    def test_file_without_yaml_suffix_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            profile = pathlib.Path(directory)
            (profile / "example.yml").write_text("{}", encoding="utf-8")
            with self.assertRaises(ValueError):
                read_profile(profile)


class ApprovalTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.catalog = pathlib.Path(directory.name)

    def test_without_the_approved_list_every_record_is_rejected(self):
        records = read_profile(TESTS / "valid")
        found = check(records, load_licenses(self.catalog))
        self.assertEqual(found, [f"{stem}: license не зі списку" for stem in records])

    def test_license_list_must_be_a_list_of_strings(self):
        for text in ("", "Example-1.0\n", "Example-1.0: rejected\n", "- 1\n"):
            with self.subTest(text=text):
                (self.catalog / "licenses.yaml").write_text(text, encoding="utf-8")
                with self.assertRaises(ValueError):
                    load_licenses(self.catalog)

    def test_approved_licenses_are_apache_and_mit(self):
        self.assertEqual(load_licenses(CATALOG), {"Apache-2.0", "MIT"})

    def test_record_outside_the_checked_profiles_is_rejected(self):
        for name in ("local", "prod", "tests", "unknown"):
            (self.catalog / name).mkdir()
        (self.catalog / "extra.yaml").write_text("{}", encoding="utf-8")
        self.assertEqual(stray_entries(self.catalog), ["extra.yaml", "unknown"])


class CatalogTest(unittest.TestCase):
    def test_no_entries_outside_the_checked_profiles(self):
        self.assertEqual(stray_entries(CATALOG), [])

    def test_profiles_match_contract(self):
        licenses = load_licenses(CATALOG)
        for profile in PROFILES:
            with self.subTest(profile=profile):
                records = read_profile(CATALOG / profile)
                print(f"{profile}: записів {len(records)}")
                self.assertEqual(check(records, licenses), [])


if __name__ == "__main__":
    unittest.main()
