#!/usr/bin/env python3
"""Renders charts for every profile and checks manifests against schemas and the image policy."""

import argparse
import hashlib
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import time

import yaml

REPO = pathlib.Path(__file__).resolve().parents[2]
PROFILES = ("local", "local-lite", "ci", "prod")
CHART_ROOTS = ("platform", "apps", "serving")
# Charts read files from these directories through relative symlinks.
COPIED = (*CHART_ROOTS, "observability")
POLICY = REPO / "policies" / "images" / "public-images.yaml"
WORKLOADS = {"Pod", "Deployment", "StatefulSet", "DaemonSet", "ReplicaSet", "Job", "CronJob"}
# No JSON schema is published for the CRD kind itself.
SKIPPED_KINDS = ("CustomResourceDefinition",)
# Without an Application and own values these profiles of a chart use values-local.yaml.
FOLLOWS_LOCAL = {"platform/security/openbao": ("local-lite", "ci")}
SCHEMAS = (
    "https://raw.githubusercontent.com/yannh/kubernetes-json-schema/d1c4696e4196b30341bd6831f1eaead0585ce936/"
    "{{ .NormalizedKubernetesVersion }}-standalone{{ .StrictSuffix }}/{{ .ResourceKind }}{{ .KindSuffix }}.json",
    "https://raw.githubusercontent.com/datreeio/CRDs-catalog/b2fda0af6c83ddb67f0f3190d0170c5daac622e6/"
    "{{.Group}}/{{.ResourceKind}}_{{.ResourceAPIVersion}}.json",
)


# Charts of the chat demo: their images exist only in the local registry, so no other profile can install them.
LOCAL_ONLY = ("apps/indexer/chart", "apps/mcp-servers/chart")
# scripts/local/registry.sh serves images at this host number of the local subnet.
LOCAL_REGISTRY = ".230:5000/"


class CheckError(Exception):
    pass


def run(args, attempts=1):
    for attempt in range(1, attempts + 1):
        result = subprocess.run(args, capture_output=True, encoding="utf-8", check=False)
        if result.returncode == 0 or attempt == attempts:
            return result
        time.sleep(5 * attempt)


def one_line(text):
    return " ".join(text.split())


def cluster_setting(name):
    text = (REPO / "scripts" / "local" / "up.sh").read_text(encoding="utf-8")
    match = re.search(rf"^{name}=(\S+)$", text, re.MULTILINE)
    if not match:
        raise CheckError(f"scripts/local/up.sh: {name} is not set")
    return match.group(1)


class Checker:
    def __init__(self, root, work):
        self.root = root
        self.work = work
        self.kube = cluster_setting("kubernetes_version")
        self.local_registry = cluster_setting("subnet").removesuffix(".0/24") + LOCAL_REGISTRY
        # chart path -> profiles in which an Application renders it
        self.deployed = {}
        # chart path -> sets of value files that its Applications share between profiles
        self.shared = {}
        self.covered = {}
        self.failures = []
        # document text -> {file: set of profiles}
        self.documents = {}
        self.renders = {}
        self.prepared = {}

    def fail(self, label, rule, message):
        self.failures.append(f"FAIL {label}: {rule}: {one_line(message)}")

    def add(self, text, file, profiles=()):
        if not any(line.strip() and not line.lstrip().startswith("#") for line in text.splitlines()):
            return
        self.documents.setdefault(text.strip() + "\n", {}).setdefault(file, set()).update(profiles)

    def add_file(self, path, file, profiles=()):
        text = path.read_text(encoding="utf-8")
        for part in re.split(r"^---(?:[ \t].*)?$", text, flags=re.MULTILINE):
            try:
                doc = yaml.safe_load(part)
            except yaml.YAMLError as error:
                self.fail(file, "yaml", str(error))
                continue
            if doc is None:
                continue
            if not isinstance(doc, dict) or not doc.get("apiVersion") or not doc.get("kind"):
                self.fail(file, "schema", "not a Kubernetes manifest: apiVersion or kind is missing")
                continue
            self.add(part, file, profiles)

    def prepare_chart(self, chart):
        """Returns a copy of the chart with its locked dependencies downloaded."""
        if chart in self.prepared:
            return self.prepared[chart]
        copy = self.work / "repo" / chart
        shutil.rmtree(copy / "charts", ignore_errors=True)
        metadata = yaml.safe_load((copy / "Chart.yaml").read_text(encoding="utf-8"))
        dependencies = metadata.get("dependencies", [])
        error = None
        if dependencies:
            if not (copy / "Chart.lock").is_file():
                error = "Chart.lock is missing, dependency versions are not locked"
            for index, dependency in enumerate(dependencies):
                url = dependency.get("repository", "")
                if not error and url.startswith("https://"):
                    name = f"{chart.replace('/', '-')}-{index}"
                    result = run(["helm", "repo", "add", name, url, "--force-update"], attempts=3)
                    error = result.stderr if result.returncode else None
            if not error:
                result = run(["helm", "dependency", "build", str(copy)], attempts=3)
                error = result.stderr if result.returncode else None
        if error:
            self.fail(f"{chart}/Chart.yaml", "dependencies", error)
        self.prepared[chart] = None if error else copy
        return self.prepared[chart]

    def render(self, chart, profile, release, namespace, options=(), source=None):
        """Renders one chart; values are passed as (flag, content) pairs."""
        copy = self.prepare_chart(chart)
        if copy is None:
            return
        key = (chart, release, namespace, tuple(options))
        if key not in self.renders:
            args = ["helm", "template", release, str(copy), "--namespace", namespace]
            args += ["--include-crds", "--kube-version", self.kube]
            for number, (flag, content) in enumerate(options):
                if flag in ("--values", "--set-file"):
                    path = self.work / f"values-{len(self.renders)}-{number}"
                    name, _, content = content.partition("=") if flag == "--set-file" else ("", "", content)
                    path.write_text(content, encoding="utf-8")
                    args += [flag, f"{name}={path}" if name else str(path)]
                else:
                    args += [flag, content]
            self.renders[key] = run(args)
        result = self.renders[key]
        if result.returncode:
            self.fail(f"{source or chart} [{profile}]", "render", result.stderr)
            return
        self.covered.setdefault(chart, set()).add(profile)
        for part in re.split(r"^---[ \t]*$", result.stdout, flags=re.MULTILINE):
            template = re.search(r"^# Source: [^/\n]+/(\S+)$", part, re.MULTILINE)
            self.add(part, f"{chart}/{template.group(1)}" if template else chart, [profile])

    def records(self, profile):
        catalog = self.root / "serving" / "catalog"
        paths = sorted((catalog / profile).glob("*.yaml")) or sorted((catalog / "tests" / "valid").glob("*.yaml"))
        return [path.read_text(encoding="utf-8") for path in paths]

    def release_values(self, chart, profile):
        """Lists the sets of extra values for charts that are installed once per model."""
        if chart == "serving/chart":
            return [[("--values", record)] for record in self.records(profile)] or [[]]
        if chart != "serving/weights":
            return [[]]
        # The catalog keeps only the digest of SHA256SUMS, so a sample listing replaces it.
        sums = f"{'a' * 64}  model.safetensors\n"
        sample = yaml.safe_dump(
            {"sha256": hashlib.sha256(sums.encode()).hexdigest(), "sourceRepo": "example-org/example-model"}
        )
        return [
            [("--values", record), ("--values", sample), ("--set-file", f"sums={sums}")]
            for record in self.records(profile)
            if yaml.safe_load(record).get("engine") != "simulator"
        ] or [[]]

    def check_charts(self):
        charts = sorted(
            path.parent.relative_to(self.root).as_posix()
            for top in CHART_ROOTS
            for path in (self.root / top).glob("**/Chart.yaml")
            if "charts" not in path.relative_to(self.root).parts[:-1]
        )
        for chart in charts:
            name = pathlib.PurePosixPath(chart).name
            # A directory named after a profile is a variant for that profile only.
            deployed = self.deployed.get(chart, set())
            profiles = ("local",) if chart in LOCAL_ONLY else [name] if name in PROFILES else PROFILES
            for profile in profiles:
                if profile in deployed:
                    continue
                base = []
                override = self.root / chart / f"values-{profile}.yaml"
                if not override.is_file() and profile in FOLLOWS_LOCAL.get(chart, ()):
                    override = self.root / chart / "values-local.yaml"
                if override.is_file():
                    base.append(("--values", override.read_text(encoding="utf-8")))
                for shared in sorted(self.shared.get(chart, {()})):
                    for extra in self.release_values(chart, profile):
                        self.render(chart, profile, name, name, [*shared, *base, *extra])

    def check_application(self, app, file, profile):
        spec = app.get("spec") or {}
        sources = spec.get("sources") or [spec.get("source") or {}]
        refs = {source["ref"]: source.get("repoURL") for source in sources if "ref" in source}
        name = (app.get("metadata") or {}).get("name", "app")
        namespace = (spec.get("destination") or {}).get("namespace", "default")
        for source in sources:
            if "ref" in source and "path" not in source:
                continue
            unsupported = sorted(set(source) & {"chart", "kustomize", "plugin"})
            if unsupported or "path" not in source:
                self.fail(f"{file} [{profile}]", "application", f"unsupported source: {unsupported or 'no path'}")
                continue
            path = source["path"].strip("/")
            target = self.root / path
            if not target.is_dir() or not target.resolve().is_relative_to(self.root.resolve()):
                self.fail(f"{file} [{profile}]", "application", f"path does not exist: {path}")
            elif (target / "Chart.yaml").is_file():
                self.render_source(source, path, file, profile, name, namespace, refs)
            else:
                pattern = "**/*.y*ml" if (source.get("directory") or {}).get("recurse") else "*.y*ml"
                for manifest in sorted(target.glob(pattern)):
                    self.add_file(manifest, manifest.relative_to(self.root).as_posix(), [profile])

    def render_source(self, source, path, file, profile, name, namespace, refs):
        helm = source.get("helm") or {}
        known = {"releaseName", "valueFiles", "values", "valuesObject", "parameters", "ignoreMissingValueFiles"}
        if set(helm) - known:
            self.fail(f"{file} [{profile}]", "application", f"unsupported helm keys: {sorted(set(helm) - known)}")
            return
        options = []
        shared = []
        for entry in helm.get("valueFiles", []):
            reference = re.fullmatch(r"\$([^/]+)/(.+)", entry)
            if reference and reference.group(1) in refs:
                target = reference.group(2)
                # Another repository is not available here: its public example stands in for it.
                if refs[reference.group(1)] != source.get("repoURL"):
                    target = re.sub(r"^clusters/prod/(?!private-example/)", "clusters/prod/private-example/", target)
                    if not target.startswith("clusters/prod/private-example/"):
                        self.fail(f"{file} [{profile}]", "application", f"no example for the other repository: {entry}")
                        return
                values = self.root / target
            else:
                values = self.root / entry.lstrip("/") if entry.startswith("/") else self.root / path / entry
            if values.is_file():
                options.append(("--values", values.read_text(encoding="utf-8")))
                inside = values.resolve().relative_to(self.root).parts
                profile_own = values.stem.startswith("values-") or set(inside) & set(PROFILES)
                if values != self.root / path / "values.yaml" and not profile_own:
                    shared.append(options[-1])
            elif not helm.get("ignoreMissingValueFiles"):
                self.fail(f"{file} [{profile}]", "application", f"values file does not exist: {entry}")
                return
        if "valuesObject" in helm:
            options.append(("--values", yaml.safe_dump(helm["valuesObject"])))
        elif "values" in helm:
            options.append(("--values", helm["values"]))
        for parameter in helm.get("parameters", []):
            flag = "--set-string" if parameter.get("forceString") else "--set"
            options.append((flag, f"{parameter['name']}={parameter.get('value', '')}"))
        self.deployed.setdefault(path, set()).add(profile)
        self.shared.setdefault(path, set()).add(tuple(shared))
        self.render(path, profile, helm.get("releaseName", name), namespace, options, source=file)

    def check_clusters(self):
        for profile in PROFILES:
            directory = self.root / "clusters" / profile
            files = [directory / "root.yaml", directory / "policies.yaml", directory / "image-policies.yaml", *sorted(directory.glob("apps/*.y*ml"))]
            for path in filter(pathlib.Path.is_file, files):
                file = path.relative_to(self.root).as_posix()
                self.add_file(path, file, [profile])
                try:
                    docs = list(yaml.safe_load_all(path.read_text(encoding="utf-8")))
                except yaml.YAMLError:
                    continue
                for doc in docs:
                    if isinstance(doc, dict) and doc.get("kind") == "Application":
                        self.check_application(doc, file, profile)

    def check_raw_manifests(self):
        paths = [
            path
            for path in sorted((self.root / "policies").glob("**/*.y*ml"))
            if "tests" not in path.relative_to(self.root).parts
        ]
        paths += sorted((self.root / "platform").glob("**/network-policy.yaml"))
        for path in paths:
            if "templates" not in path.parts and "charts" not in path.parts:
                self.add_file(path, path.relative_to(self.root).as_posix())

    def check_documents(self):
        if not self.documents:
            return
        directory = self.work / "documents"
        directory.mkdir()
        labels = {}
        workloads = {}
        for number, (text, files) in enumerate(self.documents.items()):
            path = directory / f"{number:05}.yaml"
            path.write_text(text, encoding="utf-8")
            labels[str(path)] = [
                f"{file} [{','.join(p for p in PROFILES if p in profiles)}]" if profiles else file
                for file, profiles in files.items()
            ]
            kind = re.search(r"^kind: [\"']?(\w+)", text, re.MULTILINE)
            if kind and kind.group(1) in WORKLOADS:
                # The local registry is allowed in documents that only the profiles of the local cluster use.
                used = set().union(*files.values())
                workloads[path] = bool(used) and used <= {"local", "local-lite"}
        self.check_schemas(directory, labels)
        self.check_images(workloads, labels)

    def check_schemas(self, directory, labels):
        cache = REPO / ".local" / "manifests-cache" / "schemas"
        cache.mkdir(parents=True, exist_ok=True)
        args = ["kubeconform", "-strict", "-output", "json", "-cache", str(cache)]
        args += ["-kubernetes-version", self.kube, "-skip", ",".join(SKIPPED_KINDS)]
        for location in SCHEMAS:
            args += ["-schema-location", location]
        result = run([*args, str(directory)])
        try:
            resources = json.loads(result.stdout)["resources"]
        except (ValueError, KeyError) as error:
            raise CheckError(f"kubeconform failed: {one_line(result.stderr or result.stdout)}") from error
        invalid = [r for r in resources if r["status"] in ("statusInvalid", "statusError")]
        for resource in invalid:
            details = "; ".join(f"{e['path']}: {e['msg']}" for e in resource.get("validationErrors", []))
            message = f"{resource['kind']} {resource['name']}: {details or resource['msg']}"
            for label in labels[resource["filename"]]:
                self.fail(label, "schema", message)
        if result.returncode and not invalid:
            raise CheckError(f"kubeconform failed: {one_line(result.stderr or result.stdout)}")

    def check_images(self, workloads, labels):
        def apply(paths):
            resources = self.work / "workloads.yaml"
            resources.write_text("---\n".join(p.read_text(encoding="utf-8") for p in paths), encoding="utf-8")
            return run(["kyverno", "apply", str(POLICY), "--resource", str(resources)])

        placeholder = f"docker.io/library/local-registry@sha256:{'0' * 64}"
        for path, local_only in workloads.items():
            if local_only:
                pattern = rf"{re.escape(self.local_registry)}[^\s\"']+"
                path.write_text(re.sub(pattern, placeholder, path.read_text(encoding="utf-8")), encoding="utf-8")

        # kyverno apply crashes on two resources with one name, so each batch holds a name only once.
        batches = []
        for path in workloads:
            document = yaml.safe_load(path.read_text(encoding="utf-8"))
            metadata = document.get("metadata") or {}
            identity = (document.get("kind"), metadata.get("namespace"), metadata.get("name"))
            batch = next((b for b in batches if identity not in b), None)
            if batch is None:
                batches.append(batch := {})
            batch[identity] = path
        for batch in batches:
            combined = apply(batch.values())
            if combined.returncode == 0:
                continue
            # A second pass, one workload at a time, to name the file.
            found = False
            for path in batch.values():
                result = apply([path])
                if result.returncode:
                    found = True
                    for label in labels[str(path)]:
                        self.fail(label, "policy public-images", result.stdout + result.stderr)
            if not found:
                raise CheckError(f"kyverno apply failed: {one_line(combined.stdout + combined.stderr)[:2000]}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    target = parser.add_mutually_exclusive_group()
    target.add_argument("--root", type=pathlib.Path, default=REPO, help="repository to check")
    target.add_argument("--file", type=pathlib.Path, action="append", help="check only these manifest files")
    args = parser.parse_args()
    (REPO / ".local").mkdir(exist_ok=True)
    # Repositories added here must not end up in the user's own Helm configuration.
    for name in ("cache", "config", "data"):
        os.environ[f"HELM_{name.upper()}_HOME"] = str(REPO / ".local" / "manifests-cache" / "helm" / name)
    try:
        with tempfile.TemporaryDirectory(prefix="manifests-", dir=REPO / ".local") as work:
            checker = Checker(args.root.resolve(), pathlib.Path(work))
            if args.file:
                for path in args.file:
                    checker.add_file(path, str(path))
            else:
                for top in COPIED:
                    if (checker.root / top).is_dir():
                        shutil.copytree(checker.root / top, checker.work / "repo" / top, symlinks=True)
                # Applications go first: they decide which charts are rendered without them.
                checker.check_clusters()
                checker.check_charts()
                checker.check_raw_manifests()
            checker.check_documents()
    except (CheckError, OSError, yaml.YAMLError) as error:
        print(f"ERROR: {error}")
        return 2
    for failure in sorted(set(checker.failures)):
        print(failure)
    if not checker.documents:
        print("FAIL: no manifests were found")
        return 1
    for chart, profiles in sorted(checker.covered.items()):
        print(f"Rendered {chart}: {','.join(p for p in PROFILES if p in profiles)}")
    charts = sum(1 for copy in checker.prepared.values() if copy)
    print(f"Charts: {charts}, renders: {len(checker.renders)}, unique documents: {len(checker.documents)}")
    if checker.failures:
        print(f"Failures: {len(set(checker.failures))}")
        return 1
    print("PASS: manifests")
    return 0


if __name__ == "__main__":
    sys.exit(main())
