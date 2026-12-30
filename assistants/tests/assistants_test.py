#!/usr/bin/env python3
"""Checks the department assistant descriptions in assistants/ without third-party dependencies."""

import json
import pathlib
import re
import unittest

ASSISTANTS = pathlib.Path(__file__).resolve().parents[1]
ROOT = ASSISTANTS.parent
GROUPS = ROOT / "specs/003-identity-security/contracts/groups.md"
TOOLS = ROOT / "specs/007-assistants-knowledge/contracts/mcp-tools.md"
QUESTIONS = ROOT / "images/demo-data/questions/questions.json"
MODEL_IMAGE = ROOT / "images/local-model/Dockerfile"
FIELDS = {"title", "groups", "model", "tools", "examples"}
MARK = "Демонстраційна інструкція"
RUNBOOK = ROOT / "docs/runbooks/add-assistant.md"


def rows(path):
    # Markdown table rows whose first cell is a name in backticks.
    found = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        cells = [cell.strip() for cell in line.split("|")[1:-1]]
        if cells and re.fullmatch(r"`[a-z_-]+`", cells[0]):
            found.setdefault(cells[0].strip("`"), cells[1:])
    return found


def chat_titles():
    return {group: cells[0] for group, cells in rows(GROUPS).items()}


def tool_access():
    # The all-groups marker means every group, otherwise the cell lists groups; other access is not for the assistant.
    access = {}
    for tool, cells in rows(TOOLS).items():
        cell = cells[-1]
        if cell.startswith("Усі") or tool == "read_table":
            access[tool] = set(chat_titles())
        else:
            access[tool] = set(re.findall(r"`([a-z-]+)`", cell))
    return access


def model_aliases():
    return set(re.findall(r'"--alias",\s*"([a-z0-9-]+)"', MODEL_IMAGE.read_text(encoding="utf-8")))


def questions():
    return json.loads(QUESTIONS.read_text(encoding="utf-8"))


def unique_keys(pairs):
    keys = [key for key, _ in pairs]
    if len(keys) != len(set(keys)):
        raise ValueError(f"duplicate field: {keys}")
    return dict(pairs)


def departments():
    return sorted(p for p in ASSISTANTS.iterdir() if p.is_dir() and p.name not in ("tests", "__pycache__"))


def load(path):
    config = json.loads((path / "assistant.json").read_text(encoding="utf-8"), object_pairs_hook=unique_keys)
    return config, (path / "instructions.md").read_text(encoding="utf-8")


def problems(config, instructions):
    if not isinstance(config, dict) or set(config) != FIELDS:
        return [f"fields must be exactly {sorted(FIELDS)}"]
    found = []
    for key in ("groups", "tools", "examples"):
        value = config[key]
        if not (isinstance(value, list) and value and all(isinstance(x, str) for x in value)):
            return [f"{key}: a non-empty list of strings is required"]
        if len(value) != len(set(value)):
            found.append(f"{key}: duplicates")
    titles = chat_titles()
    for group in config["groups"]:
        if titles.get(group) != config["title"]:
            found.append(f"group {group} has no chat \"{config['title']}\"")
    missing = {g for g, t in titles.items() if t == config["title"]} - set(config["groups"])
    if missing:
        found.append(f"missing groups {sorted(missing)}")
    if config["model"] not in model_aliases():
        found.append(f"model {config['model']} is not defined in the repository")
    access = tool_access()
    for tool in config["tools"]:
        if tool == "confirm_action":
            found.append("confirm_action is triggered only by an employee's click")
        elif not set(config["groups"]) <= access.get(tool, set()):
            found.append(f"tool {tool} is unknown or closed to the group")
    if "search_docs" not in config["tools"]:
        found.append("without search_docs there are no answers with sources")
    known = questions()
    for example in config["examples"]:
        if not any(
            q["question"] == example
            and q["group"] in config["groups"]
            and (q["source"] or "").startswith(q["group"] + "/")
            for q in known
        ):
            found.append(f"example without an answer in own documents: {example}")
    if MARK not in instructions:
        found.append(f'instructions lack the mark "{MARK}"')
    text = (instructions + json.dumps(config, ensure_ascii=False)).casefold()
    for q in known:
        if q["answer"] and q["answer"].casefold() in text:
            found.append(f"document fact in the assistant description: {q['id']}")
    return found


class AssistantsTest(unittest.TestCase):
    def test_departments_with_documents_are_described(self):
        documents = ROOT / "images/demo-data/documents"
        expected = {p.name for p in documents.iterdir() if p.is_dir()}
        self.assertLessEqual(expected, {p.name for p in departments()})

    def test_every_assistant_is_valid(self):
        for path in departments():
            with self.subTest(path.name):
                self.assertEqual(sorted(p.name for p in path.iterdir()), ["assistant.json", "instructions.md"])
                self.assertEqual(problems(*load(path)), [])

    def test_group_has_one_assistant(self):
        groups = [g for path in departments() for g in load(path)[0]["groups"]]
        self.assertEqual(len(groups), len(set(groups)))


class RunbookTest(unittest.TestCase):
    def setUp(self):
        self.assertTrue(RUNBOOK.is_file(), "docs/runbooks/add-assistant.md is missing")
        self.text = RUNBOOK.read_text(encoding="utf-8")

    def test_links_and_named_files_exist(self):
        targets = [RUNBOOK.parent / t.split("#")[0] for t in re.findall(r"\]\(([^)#][^)]*)\)", self.text)]
        targets += [ROOT / t for t in re.findall(r"`((?:apps|assistants|images|tests|specs|docs)/[^`<> ]+)`", self.text)]
        self.assertTrue(targets)
        for target in targets:
            with self.subTest(str(target)):
                self.assertTrue(target.exists())

    def test_make_targets_exist(self):
        named = set(re.findall(r"make (test-[a-z0-9-]+)", self.text))
        self.assertIn("test-assistants", named)
        self.assertLessEqual(named, set(re.findall(r"^(test-[a-z0-9-]+):", (ROOT / "Makefile").read_text(encoding="utf-8"), re.M)))

    def test_every_field_is_described(self):
        for field in FIELDS:
            with self.subTest(field):
                self.assertIn(f"`{field}`", self.text)


class ValidatorTest(unittest.TestCase):
    INSTRUCTIONS = MARK

    def setUp(self):
        self.valid = {
            "title": "Підтримка",
            "groups": ["support"],
            "model": "local-chat",
            "tools": ["search_docs"],
            "examples": ["Що робити з помилкою експорту EXP-101?"],
        }

    def check(self, **change):
        return problems(self.valid | change, self.INSTRUCTIONS)

    def test_accepts_valid(self):
        self.assertEqual(self.check(), [])

    def test_rejects_bad_values(self):
        for change in (
            {"title": "Продажі"},
            {"groups": ["support", "sales"]},
            {"groups": []},
            {"model": "example-chat"},
            {"tools": ["search_docs", "infra_logs"]},
            {"tools": ["search_docs", "confirm_action"]},
            {"tools": ["search_docs", "web_search"]},
            {"tools": ["calculate"]},
            {"examples": ["Скільки триває пробний період?"]},
            {"examples": ["Made-up question?"]},
            {"temperature": 0},
        ):
            with self.subTest(change):
                self.assertTrue(self.check(**change))

    def test_rejects_leaked_fact_and_unmarked_instructions(self):
        for text in (MARK + " Answer: 30 хвилин.", "No mark."):
            with self.subTest(text):
                self.assertTrue(problems(self.valid, text))

    def test_rejects_duplicate_keys(self):
        with self.assertRaises(ValueError):
            json.loads('{"model": "a", "model": "b"}', object_pairs_hook=unique_keys)


if __name__ == "__main__":
    unittest.main()
