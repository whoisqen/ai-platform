#!/usr/bin/env python3
"""Перевіряє розміщення файлів репозиторію за docs/structure.md."""

import pathlib
import re
import subprocess
import sys

SPEC_PATH = "docs/structure.md"
# Вмістом цих каталогів керують GitHub, Spec Kit і агенти, тому він не перевіряється.
FREE = {".github", ".specify", ".claude", "specs"}


class SpecError(Exception):
    pass


def section(text, title):
    match = re.search(
        rf"^## {re.escape(title)}\n(.*?)(?=^## |\Z)", text, re.MULTILINE | re.DOTALL
    )
    if not match:
        raise SpecError(f"немає розділу «{title}»")
    return match.group(1)


def tree(text, title):
    block = re.search(
        r"^```text\n(.*?)^```", section(text, title), re.MULTILINE | re.DOTALL
    )
    if not block:
        raise SpecError(f"немає дерева в розділі «{title}»")
    nodes, stack = {}, []
    for line in block.group(1).splitlines():
        item = re.match(r"^([│ ]*)[├└]── (\S+)", line)
        if not item:
            continue
        name = item.group(2)
        stack[len(item.group(1)) // 4 :] = [name.rstrip("/")]
        nodes["/".join(stack)] = name.endswith("/")
    if not nodes:
        raise SpecError(f"порожнє дерево в розділі «{title}»")
    return nodes


def pattern(template):
    parts = re.split(r"<[^>]+>", template)
    regex = "[^/]+".join(re.escape(part) for part in parts)
    return re.compile(regex + (".+" if template.endswith("/") else ""))


def templates(text):
    found = []
    for line in section(text, "Куди класти").splitlines():
        cells = line.split("|")
        if len(cells) > 3:
            found += [t for t in re.findall(r"`([^`]+)`", cells[2]) if "<" in t]
    if not found:
        raise SpecError("порожня таблиця «Куди класти»")
    return found


class Rules:
    def __init__(self, text):
        self.tree = tree(text, "Повне дерево")
        self.templates = [pattern(t) for t in templates(text)]
        self.services = {
            kind: tree(text, f"Склад {what} в `{kind}/`")
            for kind, what in (
                ("platform", "сервісу"),
                ("apps", "сервісу"),
                ("clusters", "профілю"),
            )
        }
        self.profiles = {
            node.split("/")[1]
            for node, is_dir in self.tree.items()
            if is_dir and node.count("/") == 1 and node.startswith("clusters/")
        }

    def top_dirs(self):
        return {
            node for node, is_dir in self.tree.items() if is_dir and "/" not in node
        }

    def allows(self, path):
        parts = path.split("/")
        if len(parts) == 1:
            return self.tree.get(path) is False
        if parts[0] not in self.top_dirs():
            return False
        if parts[0] in FREE or self.tree.get(path) is False:
            return True
        if len(parts) == 2 and parts[1] == "README.md" and not parts[0].startswith("."):
            return True
        if parts[0] in self.services:
            return self.allows_service(parts)
        if any(t.fullmatch(path) for t in self.templates):
            return True
        return any(self.is_leaf_dir("/".join(parts[:i])) for i in range(1, len(parts)))

    def is_leaf_dir(self, node):
        return self.tree.get(node) is True and not any(
            other.startswith(node + "/") for other in self.tree
        )

    def allows_service(self, parts):
        kind = parts[0]
        depth = 3 if kind == "platform" else 2
        if len(parts) <= depth or (
            kind == "clusters" and parts[1] not in self.profiles
        ):
            return False
        rest = parts[depth:]
        composition = self.services[kind]
        if len(rest) > 1:
            if kind == "clusters":
                return any(t.fullmatch("/".join(parts)) for t in self.templates)
            # Вміст каталогу зі складу сервісу або з дерева не деталізується.
            subdir = "/".join(parts[: depth + 1])
            return composition.get(rest[0]) is True or self.tree.get(subdir) is True
        profiles = "|".join(map(re.escape, sorted(self.profiles)))
        names = [
            re.escape(name).replace(re.escape("<профіль>"), f"(?:{profiles})")
            for name, is_dir in composition.items()
            if not is_dir
        ]
        return any(re.fullmatch(name, rest[0]) for name in names)


def check(text, paths):
    rules = Rules(text)
    return [
        f"{path}: такого місця немає в {SPEC_PATH}"
        for path in paths
        if not rules.allows(path)
    ]


def missing_readmes(text, paths):
    present = set(paths)
    used = {path.split("/")[0] for path in paths if "/" in path}
    return [
        f"{top}/README.md: каталог верхнього рівня без README.md"
        for top in sorted(used & Rules(text).top_dirs())
        if not top.startswith(".") and f"{top}/README.md" not in present
    ]


def git(*args, cwd=None):
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, encoding="utf-8"
    ).stdout


def main():
    try:
        root = pathlib.Path(git("rev-parse", "--show-toplevel").rstrip("\n"))
        listed = git(
            "ls-files", "-z", "--cached", "--others", "--exclude-standard", cwd=root
        )
        paths = sorted({p for p in listed.split("\0") if p and (root / p).exists()})
        text = (root / SPEC_PATH).read_text(encoding="utf-8")
        violations = check(text, paths) + missing_readmes(text, paths)
    except (OSError, SpecError, subprocess.CalledProcessError) as error:
        print(f"Перевірку структури не виконано: {error}")
        return 1
    for violation in violations:
        print(violation)
    if violations:
        print(f"Порушень: {len(violations)}")
        return 1
    print(f"Структура відповідає {SPEC_PATH}: {len(paths)} файлів")
    return 0


if __name__ == "__main__":
    sys.exit(main())
