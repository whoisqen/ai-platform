#!/usr/bin/env python3
"""Writes assistants.yaml, the LibreChat model specs, from assistants/<department>/."""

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


def main():
    out = pathlib.Path(sys.argv[1]) if len(sys.argv) > 1 else APP / "assistants.yaml"
    folders = sorted(p for p in ASSISTANTS.iterdir() if (p / "assistant.json").is_file())
    values = {"librechat": {"modelSpecs": {"list": [spec(f) for f in folders]}}}
    # JSON is valid YAML, so no YAML library is needed.
    out.write_text(json.dumps(values, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
