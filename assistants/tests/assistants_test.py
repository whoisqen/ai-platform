#!/usr/bin/env python3
"""Перевіряє описи асистентів відділів у assistants/ без сторонніх залежностей."""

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


def rows(path):
    # Рядки таблиць markdown, перша клітинка яких є назвою в зворотних лапках.
    found = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        cells = [cell.strip() for cell in line.split("|")[1:-1]]
        if cells and re.fullmatch(r"`[a-z_-]+`", cells[0]):
            found.setdefault(cells[0].strip("`"), cells[1:])
    return found


def chat_titles():
    return {group: cells[0] for group, cells in rows(GROUPS).items()}


def tool_access():
    # «Усі» означає всі групи, інакше в клітинці перелічені групи; решта доступів не для асистента.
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
        raise ValueError(f"повторене поле: {keys}")
    return dict(pairs)


def departments():
    return sorted(p for p in ASSISTANTS.iterdir() if p.is_dir() and p.name not in ("tests", "__pycache__"))


def load(path):
    config = json.loads((path / "assistant.json").read_text(encoding="utf-8"), object_pairs_hook=unique_keys)
    return config, (path / "instructions.md").read_text(encoding="utf-8")


def problems(department, config, instructions):
    if not isinstance(config, dict) or set(config) != FIELDS:
        return [f"поля мають бути рівно {sorted(FIELDS)}"]
    found = []
    for key in ("groups", "tools", "examples"):
        value = config[key]
        if not (isinstance(value, list) and value and all(isinstance(x, str) for x in value)):
            return [f"{key}: потрібен непорожній список рядків"]
        if len(value) != len(set(value)):
            found.append(f"{key}: повтори")
    titles = chat_titles()
    for group in config["groups"]:
        if titles.get(group) != config["title"]:
            found.append(f"група {group} не має чату «{config['title']}»")
    missing = {g for g, t in titles.items() if t == config["title"]} - set(config["groups"])
    if missing:
        found.append(f"бракує груп {sorted(missing)}")
    if config["model"] not in model_aliases():
        found.append(f"модель {config['model']} не визначена в репозиторії")
    access = tool_access()
    for tool in config["tools"]:
        if tool == "confirm_action":
            found.append("confirm_action викликає лише натискання працівника")
        elif not set(config["groups"]) <= access.get(tool, set()):
            found.append(f"інструмент {tool} невідомий або закритий для групи")
    if "search_docs" not in config["tools"]:
        found.append("без search_docs немає відповідей із джерелами")
    known = questions()
    for example in config["examples"]:
        if not any(
            q["question"] == example
            and q["group"] == department
            and (q["source"] or "").startswith(department + "/")
            for q in known
        ):
            found.append(f"приклад без відповіді у своїх документах: {example}")
    if MARK not in instructions:
        found.append(f"інструкція без позначки «{MARK}»")
    text = (instructions + json.dumps(config, ensure_ascii=False)).casefold()
    for q in known:
        if q["answer"] and q["answer"].casefold() in text:
            found.append(f"факт із документа в описі асистента: {q['id']}")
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
                self.assertEqual(problems(path.name, *load(path)), [])

    def test_group_has_one_assistant(self):
        groups = [g for path in departments() for g in load(path)[0]["groups"]]
        self.assertEqual(len(groups), len(set(groups)))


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
        return problems("support", self.valid | change, self.INSTRUCTIONS)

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
            {"examples": ["Вигадане питання?"]},
            {"temperature": 0},
        ):
            with self.subTest(change):
                self.assertTrue(self.check(**change))

    def test_rejects_leaked_fact_and_unmarked_instructions(self):
        for text in (MARK + " Відповідай: 30 хвилин.", "Без позначки."):
            with self.subTest(text):
                self.assertTrue(problems("support", self.valid, text))

    def test_rejects_duplicate_keys(self):
        with self.assertRaises(ValueError):
            json.loads('{"model": "a", "model": "b"}', object_pairs_hook=unique_keys)


if __name__ == "__main__":
    unittest.main()
