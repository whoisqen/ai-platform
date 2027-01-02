#!/usr/bin/env python3
"""Checks that every placeholder of the prod renders is overlaid from the private values repository."""

import argparse
import pathlib
import re
import sys

import yaml

REPO = pathlib.Path(__file__).resolve().parents[2]
EXAMPLES = "clusters/prod/private-example"
PRIVATE_FILE = "clusters/prod/{}.yaml"
# Installed with helm, so there is no Application: the overlay is passed with -f.
BY_HAND = {"argocd": ("platform/delivery/argocd", ("values-prod.yaml",))}
HOST = re.compile(
    r"(?<![\w.$-])(?:(?:[a-z0-9-]+\.)*(?:test|invalid)|(?:[a-z0-9-]+\.)*example\.(?:com|net|org))(?![\w-]|\.\w)"
)
NETWORK = re.compile(r"(?<![\d.])(?:192\.0\.2|198\.51\.100|203\.0\.113)\.\d{1,3}(?:/\d{1,2})?(?![\d.])")
ADDRESS = re.compile(r"[a-z]+://([^/\s\"':]+)|(?<![\d.])(\d{1,3}(?:\.\d{1,3}){3}/\d{1,2})")
COMMENT = re.compile(r"(^|\s)#.*$", re.MULTILINE)
TOKEN = re.compile(r"[^\s\"'`,\[\]{}()<>|=]+")


def is_placeholder(text):
    # A single label such as "test" is not a hostname.
    return bool(NETWORK.search(text)) or any("." in m.group(0) for m in HOST.finditer(text))


def placeholders(value):
    """Returns the words of a value, or of anything nested in it, that hold a placeholder."""
    if isinstance(value, dict):
        return set().union(set(), *(placeholders(v) for v in value.values()))
    if isinstance(value, list):
        return set().union(set(), *(placeholders(v) for v in value))
    if not isinstance(value, str):
        return set()
    return {word.rstrip(".:;") for word in TOKEN.findall(value) if is_placeholder(word)}


def leaves(values, prefix=()):
    """Key paths of a mapping; Helm replaces lists as a whole, so a list is a leaf."""
    if isinstance(values, dict) and values:
        for key, value in values.items():
            yield from leaves(value, (*prefix, str(key)))
    elif prefix:
        yield prefix, values


def merge(base, extra):
    for key, value in extra.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            merge(base[key], value)
        else:
            base[key] = merge({}, value) if isinstance(value, dict) else value
    return base


def load(path):
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def overlaps(path, other):
    length = min(len(path), len(other))
    return path[:length] == other[:length]


def parameter_path(name):
    return tuple(re.sub(r"\[\d+\]", "", name).split("."))


def chart_files(directory, values):
    """Templates and raw manifests; value files are read from the Application instead."""
    chart = (directory / "Chart.yaml").is_file()
    for path in sorted(directory.rglob("*")):
        parts = path.relative_to(directory).parts
        if not path.is_file() or {"tests", "charts"} & set(parts) or path.suffix == ".md":
            continue
        if parts[-1] == "Chart.lock" or (chart and re.fullmatch(r"values(-[\w-]+)?\.yaml", parts[-1])):
            continue
        if path not in values:
            yield path


class Check:
    def __init__(self, root):
        self.root = root
        self.failures = []
        # file of an Application -> address of its private source
        self.repositories = {}

    def fail(self, label, message):
        self.failures.append(f"FAIL {label}: {message}")

    def examples(self):
        return {path.stem: path for path in sorted((self.root / EXAMPLES).glob("*.yaml"))}

    def app(self, name, label, directory, public, private_at, inline):
        """public is the ordered value files; private_at counts those before the overlay, None without one."""
        merged = {}
        for path in public:
            merge(merged, load(path))
        later = [keys for path in public[private_at or 0:] for keys, _ in leaves(load(path))] if private_at is not None else []
        for values in inline["values"]:
            merge(merged, values)
        for keys, value in inline["parameters"]:
            node = merged
            for key in keys[:-1]:
                node = node.setdefault(key, {})
            node[keys[-1]] = value
        winning = [keys for values in inline["values"] for keys, _ in leaves(values)]
        winning += [keys for keys, _ in inline["parameters"]]

        example = self.examples().get(name)
        overlay = load(example) if example else {}
        shown = dict(leaves(overlay))
        wanted = {keys: value for keys, value in leaves(merged) if placeholders(value)}

        for keys, value in wanted.items():
            dotted = ".".join(keys)
            if keys not in shown:
                self.fail(label, f"{dotted}: placeholder has no entry in {EXAMPLES}/{name}.yaml")
            elif shown[keys] == value or placeholders(value) & placeholders(shown[keys]):
                self.fail(label, f"{dotted}: the example must hold a different fake value")

        covered = set().union(set(), *(placeholders(value) for keys, value in wanted.items() if keys in shown))
        for path in chart_files(directory, public) if directory else []:
            text = COMMENT.sub(r"\1", path.read_text(encoding="utf-8", errors="ignore"))
            for word in sorted(placeholders(text) - covered):
                self.fail(path.relative_to(self.root).as_posix(), f"{word}: placeholder of {name} is not overlaid")

        if not example:
            return
        file = f"{EXAMPLES}/{name}.yaml"
        for keys, value in shown.items():
            dotted = ".".join(keys)
            if keys not in wanted:
                self.fail(file, f"{dotted}: stale, no public placeholder has this key")
            if any(overlaps(keys, other) for other in winning):
                self.fail(label, f"{dotted}: set in valuesObject, values or parameters, which win over the overlay")
            if any(overlaps(keys, other) for other in later):
                self.fail(label, f"{dotted}: a value file after the overlay sets it")
            for match in ADDRESS.finditer(yaml.safe_dump(value)):
                address = match.group(1) or match.group(2)
                if not is_placeholder(address):
                    self.fail(file, f"{dotted}: {address} is not a fake address")

    def application(self, path):
        name = path.stem
        label = path.relative_to(self.root).as_posix()
        spec = load(path)["spec"]
        sources = spec.get("sources") or [spec["source"]]
        private = [s for s in sources if s.get("ref") == "private"]
        for source in private:
            self.repositories[label] = source["repoURL"]
            if "path" in source or source.get("targetRevision") != "main":
                self.fail(label, "the private source must have targetRevision main and no path")
        charts = [s for s in sources if "path" in s and "ref" not in s]
        if len(charts) != 1:
            self.fail(label, "expected one source with a path")
            return
        directory = self.root / charts[0]["path"]
        helm = charts[0].get("helm") or {}
        public = [directory / "values.yaml"] if (directory / "values.yaml").is_file() else []
        private_at = None
        for entry in helm.get("valueFiles", []):
            if entry.startswith("$"):
                if entry != "$private/" + PRIVATE_FILE.format(name) or not private:
                    self.fail(label, f"{entry}: expected $private/{PRIVATE_FILE.format(name)} with a ref private source")
                private_at = len(public)
            elif directory / entry not in public:
                public.append(directory / entry)
        if name in self.examples():
            if private_at is None:
                self.fail(label, f"does not reference $private/{PRIVATE_FILE.format(name)}")
        elif private_at is not None:
            self.fail(label, f"{EXAMPLES}/{name}.yaml is missing")
        if private and private_at is None:
            self.fail(label, "has a private source and no private value file")
        if helm.get("ignoreMissingValueFiles"):
            self.fail(label, "ignoreMissingValueFiles would hide a missing private file")
        inline = {"values": [], "parameters": []}
        if helm.get("values"):
            inline["values"].append(yaml.safe_load(helm["values"]))
        if helm.get("valuesObject"):
            inline["values"].append(helm["valuesObject"])
        for parameter in helm.get("parameters", []):
            inline["parameters"].append((parameter_path(parameter["name"]), parameter.get("value", "")))
        self.app(name, label, directory, public, private_at, inline)

    def run(self):
        apps = sorted((self.root / "clusters" / "prod" / "apps").glob("*.yaml"))
        if not apps:
            self.fail("clusters/prod/apps", "no applications")
        for path in apps:
            self.application(path)
        for name, (chart, values) in BY_HAND.items():
            directory = self.root / chart
            if not directory.is_dir():
                continue
            public = [directory / entry for entry in ("values.yaml", *values)]
            self.app(name, chart, directory, public, None, {"values": [], "parameters": []})
        known = {path.stem for path in apps} | set(BY_HAND)
        for name in sorted(set(self.examples()) - known):
            self.fail(f"{EXAMPLES}/{name}.yaml", "stale, no application has this name")
        if len(set(self.repositories.values())) > 1:
            listed = ", ".join(f"{file}: {url}" for file, url in sorted(self.repositories.items()))
            self.fail("clusters/prod/apps", f"private sources must use one repository address: {listed}")
        return sorted(set(self.failures))


def check(root):
    return Check(root).run()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=pathlib.Path, default=REPO, help="repository to check")
    failures = check(parser.parse_args().root.resolve())
    for failure in failures:
        print(failure)
    if failures:
        print(f"Failures: {len(failures)}")
        return 1
    print("PASS: private values")
    return 0


if __name__ == "__main__":
    sys.exit(main())
