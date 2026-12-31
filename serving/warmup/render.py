#!/usr/bin/env python3
"""Prints the chart value warmupPrompts of one catalog model from the department assistants (006 T009)."""

import json
import pathlib
import sys

import yaml

GATEWAY = pathlib.Path(__file__).resolve().parents[2] / "apps" / "gateway"


def load(name):
    return yaml.safe_load((GATEWAY / name).read_text(encoding="utf-8"))


def prompts(model, assistants):
    names = {m["name"]: m for m in load("routes.yaml")["departments"]["models"]}
    salts = load("cache-salt.yaml")["salts"]
    found = []
    for folder in sorted(p for p in assistants.iterdir() if (p / "assistant.json").is_file()):
        name = json.loads((folder / "assistant.json").read_text(encoding="utf-8"))["model"]
        route = names.get(name)
        if route is None or route["backend"] != model:
            continue
        prompt = {"system": (folder / "instructions.md").read_text(encoding="utf-8")}
        if name in salts:
            prompt["cacheSalt"] = salts[name]
        if route.get("chatTemplateKwargs"):
            prompt["chatTemplateKwargs"] = route["chatTemplateKwargs"]
        if prompt not in found:
            found.append(prompt)
    return found


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit("usage: render.py <catalog model> <assistants directory>")
    print(json.dumps({"warmupPrompts": prompts(sys.argv[1], pathlib.Path(sys.argv[2]))}, ensure_ascii=False, indent=2))
