#!/usr/bin/env python3
"""Fails when a dashboard queries a metric that is not in metric-names.txt or recorded by a rule."""

import json
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
DASHBOARDS = ROOT / "observability" / "dashboards"
sys.path.insert(0, str(DASHBOARDS))
sys.dont_write_bytecode = True

from dashboards_test import panels, query_metrics  # noqa: E402


def exposed():
    """Snapshot of component series names plus the names recorded by our rules."""
    lines = (DASHBOARDS / "metric-names.txt").read_text(encoding="utf-8").splitlines()
    names = {line.strip() for line in lines if line.strip() and not line.startswith("#")}
    for rules in (ROOT / "observability" / "alerts").glob("*.yaml"):
        names |= set(re.findall(r"^\s*- record:\s*(\S+)", rules.read_text(encoding="utf-8"), re.M))
    return names


def queries(dashboard):
    for panel in panels(dashboard.get("panels", [])):
        for target in panel.get("targets", []):
            yield panel["title"], query_metrics(target["expr"])
    for variable in dashboard.get("templating", {}).get("list", []):
        match = re.fullmatch(r"label_values\((.+), \w+\)", str(variable.get("query")))
        if match:
            yield f"variable {variable['name']}", query_metrics(match[1])


def main(folder):
    known, files = exposed(), sorted(folder.glob("*.json"))
    if not files:
        sys.exit(f"no dashboards in {folder}")
    missing = [
        f"{path.name}: {title}: {metric}"
        for path in files
        for title, metrics in queries(json.loads(path.read_text(encoding="utf-8")))
        for metric in sorted(metrics - known)
    ]
    if missing:
        sys.exit("unknown metrics:\n" + "\n".join(missing))
    print(f"dashboard metrics: {len(files)} dashboards checked")


if __name__ == "__main__":
    main(pathlib.Path(sys.argv[1]) if len(sys.argv) > 1 else DASHBOARDS)
