#!/usr/bin/env python3
"""Перевіряє тестових користувачів local за contracts/groups.md."""

import pathlib
import re
import unittest

HERE = pathlib.Path(__file__).resolve().parent
CONTRACT = HERE.parents[1] / "specs/003-identity-security/contracts/groups.md"
FIELDS = ["username", "email", "firstName", "lastName", "groups"]


def parse(text):
    # У stdlib немає YAML, тому приймається лише вузька форма; решта є помилкою.
    lines = [x for x in text.splitlines() if x.strip() and not x.startswith("#")]
    if not lines or lines[0] != "users:" or (len(lines) - 1) % len(FIELDS):
        raise ValueError("очікується users: і по п'ять полів на користувача")
    users = []
    for number, line in enumerate(lines[1:]):
        index = number % len(FIELDS)
        key = FIELDS[index]
        prefix = ("  - " if index == 0 else "    ") + f"{key}: "
        value = line.removeprefix(prefix)
        form = r"\[([a-z-]*)\]" if key == "groups" else r"([A-Za-z0-9@.-]+)"
        match = re.fullmatch(form, value)
        if not line.startswith(prefix) or not match:
            raise ValueError(f"неочікуваний рядок: {line!r}")
        if index == 0:
            users.append({})
        value = match.group(1)
        users[-1][key] = ([value] if value else []) if key == "groups" else value
    return users


def contract_groups():
    text = CONTRACT.read_text(encoding="utf-8")
    return re.findall(r"^\| `([a-z-]+)` \|", text, re.MULTILINE)


class UsersTest(unittest.TestCase):
    def setUp(self):
        self.users = parse((HERE / "users.yaml").read_text(encoding="utf-8"))

    def test_one_user_per_group_and_one_without(self):
        groups = contract_groups()
        self.assertTrue(groups)
        expected = sorted([[group] for group in groups] + [[]])
        self.assertEqual(sorted(user["groups"] for user in self.users), expected)

    def test_names_are_unique_and_fictional(self):
        for key in ("username", "email"):
            values = [user[key] for user in self.users]
            self.assertEqual(len(values), len(set(values)), key)
        for user in self.users:
            self.assertEqual(user["email"], f"{user['username']}@example.test")
            self.assertEqual(user["firstName"], "Test")


class ParserTest(unittest.TestCase):
    VALID = (
        "users:\n  - username: a\n    email: a@example.test\n"
        "    firstName: Test\n    lastName: A\n    groups: []\n"
    )

    def test_accepts_valid(self):
        self.assertEqual(parse(self.VALID)[0]["groups"], [])

    def test_rejects_credentials(self):
        for line in ("    password: x\n", "    credentials: []\n"):
            with self.assertRaises(ValueError):
                parse(self.VALID + line)
        with self.assertRaises(ValueError):
            parse(self.VALID.replace("lastName: A", "password: A"))


if __name__ == "__main__":
    unittest.main()
