#!/usr/bin/env python3
"""Writes assistants.yaml, the LibreChat model specs, from assistants/<department>/."""

import hashlib
import json
import pathlib
import sys

APP = pathlib.Path(__file__).resolve().parent
ASSISTANTS = APP.parents[1] / "assistants"
# Which MCP server of config.yaml offers each tool.
SERVERS = {"search_docs": "search", "calculate": "calc"}


def spec(folder):
    described = json.loads((folder / "assistant.json").read_text(encoding="utf-8"))
    unknown = [t for t in described["tools"] if t not in SERVERS]
    if unknown:
        sys.exit(f"{folder.name}: no MCP server is configured for {unknown}")
    return {
        "name": folder.name,
        "label": described["title"],
        "preset": {
            "endpoint": "Platform",
            "model": described["model"],
            "promptPrefix": (folder / "instructions.md").read_text(encoding="utf-8"),
        },
        "mcpServers": [SERVERS[t] for t in described["tools"]],
        "conversation_starters": described["examples"],
    }


def prompt_version(specs):
    # One value for all assistants: endpoint headers cannot differ between model specs.
    prompts = sorted((s["name"], s["preset"]["promptPrefix"]) for s in specs)
    return hashlib.sha256(json.dumps(prompts, ensure_ascii=False).encode("utf-8")).hexdigest()[:12]


def main():
    out = pathlib.Path(sys.argv[1]) if len(sys.argv) > 1 else APP / "assistants.yaml"
    folders = sorted(p for p in ASSISTANTS.iterdir() if (p / "assistant.json").is_file())
    specs = [spec(f) for f in folders]
    values = {"promptVersion": prompt_version(specs), "librechat": {"modelSpecs": {"list": specs}}}
    # JSON is valid YAML, so no YAML library is needed.
    out.write_text(json.dumps(values, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
