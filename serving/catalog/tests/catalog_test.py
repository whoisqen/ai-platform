#!/usr/bin/env python3
"""Перевіряє каталог моделей за schema.json і правилами між полями та записами."""

import copy
import hashlib
import json
import pathlib
import re
import tempfile
import unittest

import jsonschema
import yaml

TESTS = pathlib.Path(__file__).resolve().parent
CATALOG = TESTS.parent
PROFILES = ("local", "prod")
# vllm input kind to the catalog limit that bounds it
# 005 T050: the only records whose server may run code from the weights repository, both on vllm
REMOTE_CODE_RECORDS = {"qwen-shared", "qwen-closed"}
MEDIA_LIMITS = {"image": "images", "video": "videos", "audio": "audioMB"}
# запис поза каталогами профілів обійшов би всі перевірки
ENTRIES = {*PROFILES, "tests", "schema.json", "licenses.yaml", "gpu-types.yaml"}
# 005 T050: remote code was approved for these checkpoint files only; a new revision or sum needs a new review
REVIEWED_REMOTE_CODE = {
    name: (
        "Qwen/Qwen4-35B-A3B-FP8",
        "96ea0a8503cae69ab63ba4710bce595e50d2998e",
        "419a343b75b48e2d7c7925e40f26cd86b7556aa151ec755e23d9cccc4d98eb77",
    )
    for name in ("qwen-shared", "qwen-closed")
}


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
        repeats = record.get("repetitionDetection")
        if repeats and repeats["minPatternSize"] > repeats["maxPatternSize"]:
            found.append(f"{stem}: repetitionDetection.minPatternSize більше за maxPatternSize")
        if "thinkingTokenBudget" in record and record["thinkingTokenBudget"] >= context.get("output", 0):
            found.append(f"{stem}: thinkingTokenBudget не менше за context.output")
        if record.get("trustRemoteCode") and (
            record["name"] not in REMOTE_CODE_RECORDS or record["engine"] != "vllm"
        ):
            found.append(f"{stem}: trustRemoteCode is not allowed for this record")
        if replicas["min"] > replicas["max"]:
            found.append(f"{stem}: replicas.min більше за max")
        if record["engine"] == "vllm":
            for kind, field in MEDIA_LIMITS.items():
                if kind in record["inputs"] and not record.get("limits", {}).get(field):
                    found.append(f"{stem}: inputs {kind} requires limits.{field}")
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

    def test_media_input_requires_its_limit(self):
        # without a limit the server keeps its own default for that input
        for kind, field in (("image", "images"), ("video", "videos"), ("audio", "audioMB")):
            for value in (None, 0):
                with self.subTest(kind=kind, value=value):
                    record = copy.deepcopy(self.chat)
                    record["inputs"] = ["text", kind]
                    record["limits"] = {} if value is None else {field: value}
                    self.records["example-chat"] = record
                    self.assert_violation(f"example-chat: inputs {kind} requires limits.{field}")

    def test_vllm_record_without_limits_cannot_take_media(self):
        del self.chat["limits"]
        self.chat["inputs"] = ["text", "audio"]
        self.assert_violation("example-chat: inputs audio requires limits.audioMB")

    def test_mutual_fallback_is_allowed(self):
        self.records["example-embed"]["fallback"] = "example-chat"
        self.assertEqual(check(self.records, self.licenses), [])

    def test_repeat_pattern_range_is_ordered(self):
        self.chat["repetitionDetection"] = {"minPatternSize": 20, "maxPatternSize": 10, "minCount": 3}
        self.assert_violation("example-chat: repetitionDetection.minPatternSize більше за maxPatternSize")

    def test_thinking_budget_fits_the_output(self):
        self.chat.update(reasoningParser="qwen4", thinkingTokenBudget=self.chat["context"]["output"])
        self.assert_violation("example-chat: thinkingTokenBudget не менше за context.output")

    def test_remote_code_is_refused_for_another_record(self):
        self.chat["trustRemoteCode"] = True
        self.assert_violation("example-chat: trustRemoteCode is not allowed for this record")

    def test_remote_code_is_refused_for_another_engine(self):
        record = {**self.chat, "name": "qwen-shared", "engine": "llamacpp", "trustRemoteCode": True}
        del record["fallback"]
        self.assertEqual(
            check({"qwen-shared": record}, self.licenses),
            ["qwen-shared: trustRemoteCode is not allowed for this record"],
        )

    def test_duplicate_name(self):
        self.records["example-copy"] = copy.deepcopy(self.chat)
        self.assert_violation("example-copy: name не збігається з назвою файлу")

    def test_duplicate_yaml_key_is_rejected(self):
        with self.assertRaises(yaml.YAMLError):
            yaml.load("license: a\nlicense: b\n", Loader=UniqueKeyLoader)


class GenerationLimitsTest(unittest.TestCase):
    """005 T027: repeat detection and the reasoning limit of the prod records."""

    def setUp(self):
        self.records = read_profile(CATALOG / "prod")

    def test_every_generating_model_stops_repeats(self):
        for stem, record in self.records.items():
            if "output" in record["context"]:
                self.assertIn("repetitionDetection", record, stem)

    def test_models_of_the_reasoning_route_limit_thinking(self):
        # The reasoning route and its one-step fallback (apps/gateway/routes.yaml).
        deepseek = self.records["deepseek"]
        for stem, budget in [("deepseek", 32768), (deepseek["fallback"], 24576)]:
            self.assertEqual(self.records[stem].get("thinkingTokenBudget"), budget, stem)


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


class ProdProfileTest(unittest.TestCase):
    """The prod records match the pinned sources, the schedule and the route rules."""

    SUMS = CATALOG.parent / "weights" / "sums"

    def setUp(self):
        self.records = read_profile(CATALOG / "prod")

    def test_prod_models_are_listed(self):
        self.assertEqual(
            {name: (r["model"], r["sourceRepo"], r["license"], r["pool"]) for name, r in self.records.items()},
            {
                "deepseek": ("DeepSeek-V4.1-Flash-1214", "deepseek-ai/DeepSeek-V4.1-Flash-1214", "MIT", "deepseek"),
                "qwen-shared": ("Qwen4-35B-A3B-FP8", "Qwen/Qwen4-35B-A3B-FP8", "Apache-2.0", "shared"),
                "qwen-closed": ("Qwen4-35B-A3B-FP8", "Qwen/Qwen4-35B-A3B-FP8", "Apache-2.0", "closed"),
            },
        )

    def test_checksum_is_of_the_committed_list(self):
        for name, record in self.records.items():
            with self.subTest(record=name):
                listing = (self.SUMS / f"{record['sourceRepo'].split('/')[1]}.sha256").read_bytes()
                self.assertEqual(record["sha256"], hashlib.sha256(listing).hexdigest())
                lines = listing.decode().splitlines()
                for line in lines:
                    self.assertRegex(line, r"^[0-9a-f]{64}  [A-Za-z0-9._/-]+$")
                files = [line[66:] for line in lines]
                self.assertEqual(files, sorted(set(files)))
                self.assertIn("config.json", files)
                self.assertTrue(any(f.endswith(".safetensors") for f in files))

    def test_remote_code_is_pinned_to_the_reviewed_files(self):
        self.assertEqual(
            {
                name: (r["sourceRepo"], r["revision"], r["sha256"])
                for name, r in self.records.items()
                if r.get("trustRemoteCode")
            },
            REVIEWED_REMOTE_CODE,
        )

    def test_applications_do_not_override_the_record(self):
        # a later values file or inline value would bypass the pinned record
        pinned = {"name", "engine", "sourceRepo", "revision", "sha256", "trustRemoteCode"}
        root = CATALOG.parents[1]
        for path in sorted(root.glob("clusters/*/apps/*.yaml")):
            source = load(path)["spec"].get("source", {})
            if source.get("path") != "serving/chart":
                continue
            helm = source["helm"]
            with self.subTest(application=str(path.relative_to(root))):
                self.assertLessEqual(set(helm), {"valueFiles", "valuesObject"})
                self.assertFalse(pinned & set(helm.get("valuesObject", {})))
                for name in helm["valueFiles"]:
                    values = (root / "serving" / "chart" / name).resolve()
                    if values.parent.parent != CATALOG:
                        self.assertFalse(pinned & set(load(values) or {}), name)

    def test_deepseek_serves_only_developers_and_falls_back_one_way(self):
        self.assertEqual(self.records["deepseek"]["groups"], ["developers"])
        self.assertEqual(self.records["deepseek"]["fallback"], "qwen-shared")
        for name in ("qwen-shared", "qwen-closed"):
            self.assertNotIn("fallback", self.records[name])

    def test_replicas_are_set_per_model_and_follow_the_schedule(self):
        schedule = load(CATALOG.parent / "schedule.yaml")["schedule"]["pools"]
        for name, record in self.records.items():
            with self.subTest(record=name):
                expected = {"min": schedule[record["pool"]].get("always", 0), "max": 4}
                self.assertEqual(record["replicas"], expected)


class ModelEgressTest(unittest.TestCase):
    """Policies add up, so no policy outside serving/ may reach the model server pods with egress."""

    ROOT = CATALOG.parents[1]
    DEPLOYED = ("apps", "clusters", "infra", "observability", "platform", "policies")
    CLUSTERWIDE = {"CiliumClusterwideNetworkPolicy", "AdminNetworkPolicy", "BaselineAdminNetworkPolicy"}

    def policy_documents(self):
        """Yields (file, text) of every policy document; templates cannot be parsed as YAML."""
        for top in self.DEPLOYED:
            for path in sorted((self.ROOT / top).rglob("*")):
                if path.suffix not in (".yaml", ".yml", ".tpl") or "charts" in path.parts:
                    continue
                for text in re.split(r"^---.*$", path.read_text(encoding="utf-8"), flags=re.MULTILINE):
                    if re.search(r"\bkind:\s*[\"']?\w*NetworkPolicy\b", text):
                        yield str(path.relative_to(self.ROOT)), text

    def test_only_the_model_chart_is_installed_into_the_models_namespace(self):
        for path in sorted(self.ROOT.glob("clusters/*/apps/*.yaml")):
            spec = load(path)["spec"]
            if spec["destination"]["namespace"] == "models":
                with self.subTest(application=str(path.relative_to(self.ROOT))):
                    self.assertEqual(spec["source"]["path"], "serving/chart")

    def test_no_policy_outside_serving_belongs_to_the_models_namespace(self):
        documents = list(self.policy_documents())
        self.assertTrue(documents)
        for path, text in documents:
            with self.subTest(path=path):
                # the namespace of the policy itself, not of a peer it names
                for value in re.findall(r"(?m)^(?:  |metadata:.*?\b)namespace:[ \t]*([^\n,}]+)", text):
                    self.assertNotEqual(value.strip(" \"'"), "models")
                    self.assertNotIn("{{", value, "a templated namespace could be models")

    def test_clusterwide_policies_grant_no_egress(self):
        found = []
        for path, text in self.policy_documents():
            if not self.CLUSTERWIDE & set(re.findall(r"\bkind:\s*(\w+)", text)):
                continue
            with self.subTest(path=path):
                document = yaml.safe_load(text)
                for spec in document.get("specs", [document.get("spec", {})]):
                    # an empty Cilium rule turns enforcement on and allows nothing
                    self.assertEqual([rule for rule in spec.get("egress", []) if rule], [])
                found.append(path)
        self.assertIn("policies/network/default-deny.yaml", found)


class LocalProfileTest(unittest.TestCase):
    """The local records match the artifacts that really run."""

    ROOT = CATALOG.parents[1]

    def setUp(self):
        self.records = read_profile(CATALOG / "local")

    def test_local_models_are_listed(self):
        self.assertEqual(
            set(self.records), {"local-chat", "local-embedding", "local-simulator", "local-simulator-next"}
        )

    def test_llamacpp_record_is_pinned_to_the_local_model_image(self):
        record = self.records["local-chat"]
        dockerfile = (self.ROOT / "images" / "local-model" / "Dockerfile").read_text(encoding="utf-8")
        checksum, revision, filename = re.search(
            r"--checksum=sha256:([0-9a-f]{64}) \\\n\s+https://huggingface\.co/ggml-org/Qwen3\.5-0\.8B-GGUF"
            r"/resolve/([0-9a-f]{40})/(\S+) /models/chat\.gguf",
            dockerfile,
        ).groups()
        sums = f"{checksum}  {filename}\n"
        self.assertEqual(record["engine"], "llamacpp")
        self.assertEqual(record["revision"], revision)
        self.assertEqual(record["sha256"], hashlib.sha256(sums.encode()).hexdigest())
        self.assertEqual(record["license"], "Apache-2.0")
        # the chart passes no --mmproj, so the record must not promise image input
        self.assertEqual(record["inputs"], ["text"])

    def test_embedding_record_is_pinned_to_the_local_model_image(self):
        record = self.records["local-embedding"]
        dockerfile = (self.ROOT / "images" / "local-model" / "Dockerfile").read_text(encoding="utf-8")
        checksum, revision, filename = re.search(
            r"--checksum=sha256:([0-9a-f]{64}) \\\n\s+https://huggingface\.co/Qwen/Qwen3-Embedding-0\.6B-GGUF"
            r"/resolve/([0-9a-f]{40})/(\S+) /models/embedding\.gguf",
            dockerfile,
        ).groups()
        sums = f"{checksum}  {filename}\n"
        self.assertEqual(record["model"], "Qwen3-Embedding-0.6B")
        self.assertEqual(record["engine"], "llamacpp")
        self.assertEqual(record["revision"], revision)
        self.assertEqual(record["sha256"], hashlib.sha256(sums.encode()).hexdigest())
        self.assertEqual(record["license"], "Apache-2.0")
        self.assertEqual(record["inputs"], ["text"])
        self.assertEqual(record["pool"], "shared")
        self.assertEqual(record["replicas"], {"min": 1, "max": 1})
        self.assertEqual(record["groups"], self.records["local-chat"]["groups"])
        # the indexer chart serves this model today: same alias and the window its server runs with
        indexer = self.ROOT / "apps" / "indexer" / "chart"
        self.assertEqual(record["name"], load(indexer / "values.yaml")["embeddings"]["model"])
        server = (indexer / "templates" / "embeddings.yaml").read_text(encoding="utf-8")
        window = int(re.search(r'--ctx-size, "(\d+)"', server).group(1))
        self.assertEqual(record["context"], {"window": window})

    def test_simulator_record_is_pinned_to_the_chart_image(self):
        record = self.records["local-simulator"]
        values = load(CATALOG.parent / "chart" / "values.yaml")
        tag, digest = re.search(r":(v[0-9.]+)@sha256:([0-9a-f]{64})$", values["images"]["simulator"]).groups()
        self.assertEqual(tag, "v1.1.0")
        self.assertEqual(record["engine"], "simulator")
        self.assertEqual(record["sha256"], digest)
        # commit of the v1.1.0 tag in llm-d/llm-d-inference-sim
        self.assertEqual(record["revision"], "c94a55a24e1508040f6821ac0d3cd315f1a99b93")
        self.assertEqual(record["license"], "Apache-2.0")
        self.assertEqual(record["replicas"], {"min": 1, "max": 3})

    def test_the_next_simulator_differs_only_by_name(self):
        stable, candidate = self.records["local-simulator"], self.records["local-simulator-next"]
        self.assertEqual({**candidate, "name": stable["name"], "replicas": stable["replicas"]}, stable)
        self.assertEqual(candidate["replicas"], {"min": 1, "max": 1})

    def test_every_assistant_has_its_model_and_group(self):
        paths = sorted(self.ROOT.glob("assistants/*/assistant.json"))
        self.assertTrue(paths)
        for path in paths:
            with self.subTest(path=path.parent.name):
                assistant = json.loads(path.read_text(encoding="utf-8"))
                record = self.records[assistant["model"]]
                self.assertLessEqual(set(assistant["groups"]), set(record["groups"]))


if __name__ == "__main__":
    unittest.main()
