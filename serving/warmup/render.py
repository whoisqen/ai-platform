#!/usr/bin/env python3
"""Prints the chart value warmupPrompts of one catalog model from the department assistants (006 T009).

With --by-group the model of an assistant is ignored: its groups pick the prod record and the gateway route.
"""

import json
import pathlib
import sys

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
GATEWAY = ROOT / "apps" / "gateway"
PROD = ROOT / "serving" / "catalog" / "prod"


def load(name):
    return yaml.safe_load((GATEWAY / name).read_text(encoding="utf-8"))


def group_routes(model, groups, names):
    """Route names of the model for the groups of an assistant, the first route of the model per group."""
    record = PROD / f"{model}.yaml"
    served = yaml.safe_load(record.read_text(encoding="utf-8"))["groups"]
    allowed = load("auth.yaml")["models"]
    found = []
    for group in (g for g in groups if g in served):
        routes = [n for n, r in names.items() if r["backend"] == model and group in allowed[n]]
        found += routes[:1]
    return list(dict.fromkeys(found))


def prompts(model, assistants, by_group=False):
    names = {m["name"]: m for m in load("routes.yaml")["departments"]["models"]}
    salts = load("cache-salt.yaml")["salts"]
    found = []
    for folder in sorted(p for p in assistants.iterdir() if (p / "assistant.json").is_file()):
        described = json.loads((folder / "assistant.json").read_text(encoding="utf-8"))
        if by_group:
            served = group_routes(model, described["groups"], names)
        else:
            served = [n for n in [described["model"]] if n in names and names[n]["backend"] == model]
        for name in served:
            prompt = {"system": (folder / "instructions.md").read_text(encoding="utf-8")}
            if name in salts:
                prompt["cacheSalt"] = salts[name]
            if names[name].get("chatTemplateKwargs"):
                prompt["chatTemplateKwargs"] = names[name]["chatTemplateKwargs"]
            if prompt not in found:
                found.append(prompt)
    return found


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if a != "--by-group"]
    if len(args) != 2:
        sys.exit("usage: render.py [--by-group] <catalog model> <assistants directory>")
    found = prompts(args[0], pathlib.Path(args[1]), by_group="--by-group" in sys.argv)
    print(json.dumps({"warmupPrompts": found}, ensure_ascii=False, indent=2))
