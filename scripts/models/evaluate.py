#!/usr/bin/env python3
"""Tests the candidate in a directory of pull request data files against the current version: 0 passed, 1 blocked, 2 error.

The files are untrusted: only listed catalog fields and instruction texts are read, every other setting comes from main.
"""

import argparse
import datetime
import json
import os
import pathlib
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import urllib.error

import yaml
from jsonschema import Draft202012Validator

import premerge
import rollback

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "quality"))
import assistant  # noqa: E402
import judge  # noqa: E402

NAMESPACE = "models"
SUFFIX = "-candidate"
MAX_FILE = 64 * 1024
# The only catalog fields a candidate may change; none of them picks an image, an argument, a volume or a resource.
ALLOWED = ("model", "sourceRepo", "revision", "sha256", "license", "context", "cache", "speculative", "reasoningParser",
           "thinkingTokenBudget")
MODEL_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
MAX_WINDOW, MAX_SPECULATIVE = 2_000_000, 32
# Only the test job may call the candidate, so no employee traffic reaches it.
TESTER = {"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "model-tests"}},
          "podSelector": {"matchLabels": {"ai-platform/job": "model-tests"}}}
# The class of platform/automation/model-tests/premerge.yaml: the candidate never preempts a working model (FR-016).
PRIORITY_CLASS = "model-premerge"


class Rejected(Exception):
    """The data or the settings cannot be tested; the message holds no file content."""


def load(path):
    return yaml.safe_load((ROOT / path).read_text(encoding="utf-8"))


def read_data(directory):
    """{path: text} of the candidate data files."""
    found = {}
    for path in sorted(directory.rglob("*")):
        if path.is_dir() and not path.is_symlink():
            continue
        name = path.relative_to(directory).as_posix()
        if path.is_symlink() or not premerge.DATA_FILES.fullmatch(name) or path.stat().st_size > MAX_FILE:
            raise Rejected("a file is not candidate data or is too large")
        found[name] = path.read_text(encoding="utf-8")
    return found


def candidate_record(path, text):
    """Returns (current record, candidate record) built from main plus the allowed fields of the file."""
    name = pathlib.PurePosixPath(path).stem
    if not (ROOT / path).is_file():
        raise Rejected("the catalog record is not on main")
    current, new = load(path), yaml.safe_load(text)
    schema = Draft202012Validator(json.loads((ROOT / "serving" / "catalog" / "schema.json").read_text(encoding="utf-8")))
    if not schema.is_valid(new):
        raise Rejected("the record does not match the catalog schema")
    changed = {key for key in current.keys() | new.keys() if current.get(key) != new.get(key)}
    if not changed or changed - set(ALLOWED):
        raise Rejected("the record is unchanged or changes a field outside the allowed list")
    window = new["context"]["window"]
    # The schema's $ anchor also accepts a trailing newline.
    if (not MODEL_NAME.fullmatch(new["model"]) or window > MAX_WINDOW or new["revision"].strip() != new["revision"]
            or new["sha256"].strip() != new["sha256"]
            or any(new["context"].get(key, 1) > window for key in ("output", "compactAt"))
            or new.get("speculative", {}).get("tokens", 1) > MAX_SPECULATIVE):
        raise Rejected("a value of the record is out of bounds")
    merged = {key: value for key, value in current.items() if key not in ALLOWED}
    merged |= {key: new[key] for key in ALLOWED if key in new}
    merged["name"] = name + SUFFIX
    return current, merged


def gateway_model(backend, record):
    """Returns (gateway name, request fields the gateway adds) for a catalog entry."""
    models = load("apps/gateway/routes.yaml")["departments"]["models"]
    model = next((m for m in models if m["backend"] == backend), None)
    if model is None:
        raise Rejected("no department route leads to this model")
    # The same fields as the gateway.rule template sets.
    extra = {"chat_template_kwargs": model["chatTemplateKwargs"]}
    if repeats := record.get("repetitionDetection"):
        extra["repetition_detection"] = {"min_pattern_size": repeats["minPatternSize"], "max_pattern_size": repeats["maxPatternSize"],
                                         "min_count": repeats["minCount"]}
    if model["name"] in load("apps/gateway/limits.yaml")["reasoning"]["models"]:
        extra["thinking_token_budget"] = record["thinkingTokenBudget"]
    return model["name"], extra


def department_model(departments):
    """The one gateway model that serves every changed department."""
    models = load("apps/gateway/auth.yaml")["models"]
    found = {next((name for name, groups in models.items() if department in groups), None) for department in departments}
    if len(found) != 1 or None in found:
        raise Rejected("the changed departments have no single gateway model")
    return found.pop()


def candidate_instructions(files, directory):
    """Copies the instructions of main and of the candidate; returns both directories and the changed departments."""
    current, new = directory / "current", directory / "candidate"
    for source in sorted((ROOT / "assistants").glob("*/instructions.md")):
        for target in (current, new):
            (target / source.parent.name).mkdir(parents=True)
            shutil.copyfile(source, target / source.parent.name / source.name)
    roles = {json.loads(p.read_text(encoding="utf-8"))["role"] for p in (ROOT / "tests" / "quality" / "sets").glob("*.json")}
    departments = []
    for path, text in files.items():
        department = pathlib.PurePosixPath(path).parent.name
        target = new / department / "instructions.md"
        # Without a question set for the department the change would pass untested.
        if department not in roles or not target.is_file():
            raise Rejected("the department has no instructions on main or no question set")
        if not text.strip() or text == target.read_text(encoding="utf-8"):
            raise Rejected("the instructions are empty or unchanged")
        target.write_text(text, encoding="utf-8")
        departments.append(department)
    return current, new, departments


def render(record, current_name, directory):
    """The objects of serving/chart for the candidate, with the settings of the application on main."""
    application = ROOT / "clusters" / "prod" / "apps" / f"{current_name}.yaml"
    if not application.is_file():
        raise Rejected("the model has no application on main")
    source = yaml.safe_load(application.read_text(encoding="utf-8"))["spec"]["source"]
    chart = ROOT / "serving" / "chart"
    catalog = f"../catalog/prod/{current_name}.yaml"
    overrides = {"autoscaling": {"enabled": False}, "canaryHold": False, "replicas": {"min": 1, "max": 1}, "drainSeconds": 30,
                 "network": {"ingressFrom": [TESTER]}}
    values = []
    for number, data in enumerate((record, source["helm"].get("valuesObject", {}), overrides)):
        values.append(directory / f"values-{number}.yaml")
        values[-1].write_text(yaml.safe_dump(data), encoding="utf-8")
    command = ["helm", "template", record["name"], str(chart), "--namespace", NAMESPACE]
    for name in source["helm"]["valueFiles"]:
        command += ["-f", str(values[0] if name == catalog else chart / name)]
    command += ["-f", str(values[1]), "-f", str(values[2])]
    done = subprocess.run(command, capture_output=True, encoding="utf-8", env={**os.environ, "HOME": str(directory)}, check=False)
    if done.returncode:
        raise Rejected("the chart does not render the candidate")
    objects = [o for o in yaml.safe_load_all(done.stdout) if o]
    if sorted(o["kind"] for o in objects) != ["Deployment", "NetworkPolicy", "Service"]:
        raise Rejected("the chart rendered unexpected objects")
    # The policy goes first, so that the pod never runs without it.
    return sorted(objects, key=lambda o: ["NetworkPolicy", "Service", "Deployment"].index(o["kind"]))


def isolate(deployment, record, current_name):
    """Settings the chart has no values for."""
    spec = deployment["spec"]["template"]["spec"]
    spec["priorityClassName"] = PRIORITY_CLASS
    # A time-sliced card shared with a working model could run out of memory.
    terms = spec.setdefault("affinity", {}).setdefault("podAntiAffinity", {}).setdefault("requiredDuringSchedulingIgnoredDuringExecution", [])
    terms.append({"topologyKey": "kubernetes.io/hostname", "labelSelector": {"matchLabels": {"app.kubernetes.io/name": "model-server"}}})
    # The operator downloads the weights under the catalog name; the chart's marker check still guards them.
    weights = f"{current_name}/{record['revision']}"
    for container in spec.get("initContainers", []):
        if container["name"] == "check-weights":
            container["command"][-2] = f"/weights/{weights}"
    for container in spec["containers"]:
        for mount in container["volumeMounts"]:
            if mount["name"] == "weights":
                mount["subPath"] = weights


class Cluster(rollback.Cluster):
    def __init__(self, namespace=NAMESPACE):
        self.namespace = namespace
        self.paths = {"Deployment": f"/apis/apps/v1/namespaces/{namespace}/deployments", "Service": f"/api/v1/namespaces/{namespace}/services",
                      "NetworkPolicy": f"/apis/networking.k8s.io/v1/namespaces/{namespace}/networkpolicies"}

    def create(self, obj):
        self._call(self.paths[obj["kind"]], "POST", obj)

    def delete(self, kind, name):
        try:
            self._call(f"{self.paths[kind]}/{name}?propagationPolicy=Background", "DELETE")
        except urllib.error.HTTPError as error:
            if error.code != 404:
                raise

    def ready(self, name):
        return self._call(f"{self.paths['Deployment']}/{name}", "GET").get("status", {}).get("readyReplicas", 0) >= 1

    def url(self, name):
        return f"http://{name}.{self.namespace}.svc.cluster.local:8000"


def remove(cluster, names, sleep, kinds=("Deployment", "Service", "NetworkPolicy")):
    """Deletes every object of the names; one failure does not keep the others."""
    failed = None
    for name in names:
        for kind in kinds:
            for attempt in range(3):
                try:
                    cluster.delete(kind, name)
                    break
                except rollback.API_ERRORS as error:
                    if attempt == 2:
                        failed = error
                    else:
                        sleep(5)
    if failed:
        raise failed


def wait_ready(cluster, name, timeout, sleep):
    deadline = time.monotonic() + timeout
    while True:
        try:
            if cluster.ready(name):
                return
        except rollback.API_ERRORS:
            pass
        if time.monotonic() >= deadline:
            raise Rejected(f"{name} did not become ready")
        sleep(10)


def compare(env, directory):
    """Runs both versions through tests/quality/run.py and returns the exit code of compare.py."""
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d%H%M%S")
    results = []
    for side in ("current", "candidate"):
        command = [sys.executable, "-B", "tests/quality/run.py", "--client", f"assistant:{side}", "--judge", "assistant:ask",
                   "--judge-model", env["JUDGE_MODEL"], "--judge-version", env["JUDGE_VERSION"], "--change", env["CHANGE"],
                   "--slo-ms", env["SLO_MS"], "--run-id", f"{side}-{stamp}"]
        for kind in ("model", "prompt", "index"):
            command += [f"--{kind}-version", env[f"{side.upper()}_{kind.upper()}" if kind != "model" else f"{side.upper()}_RELEASE"]]
        results.append(directory / f"{side}.json")
        with results[-1].open("w", encoding="utf-8") as out:
            if subprocess.run(command, cwd=ROOT, env=env, stdout=out, check=False).returncode:
                raise Rejected(f"the {side} run failed")
    command = [sys.executable, "-B", "scripts/models/compare.py", "--current", str(results[0]), "--candidate", str(results[1])]
    return subprocess.run(command, cwd=ROOT, env=env, check=False).returncode


def run_evaluation(files, cluster, env, directory, timeout, sleep):
    missing = [name for name in ("GATEWAY_URL", "SEARCH_URL", "JUDGE_URL", "SLO_MS") if not env.get(name, "").strip()]
    if missing:
        raise Rejected(f"not set: {', '.join(missing)}")
    catalog = [path for path in files if path.startswith("serving/")]
    instructions = [path for path in files if path.endswith("/instructions.md")]
    # One release at a time, and assistant.json has no evaluation.
    if bool(catalog) == bool(instructions) or len(catalog) > 1 or len(catalog) + len(instructions) != len(files):
        raise Rejected("a candidate is one catalog record or instructions only")
    index = env.get("INDEX_VERSION") or "live"
    # Settings of a side that the caller's environment must not choose.
    base = {k: v for k, v in env.items() if not k.startswith(("CURRENT_", "CANDIDATE_"))}
    base |= {"JUDGE_MODEL": env.get("JUDGE_MODEL") or judge.MODEL, "JUDGE_VERSION": env.get("JUDGE_VERSION") or judge.REVISION,
             "CURRENT_INDEX": index, "CANDIDATE_INDEX": index}
    current_instructions, new_instructions, departments = candidate_instructions({p: files[p] for p in instructions}, directory)
    version = assistant.instructions_version(current_instructions)
    base |= {"CURRENT_INSTRUCTIONS": str(current_instructions), "CURRENT_PROMPT": version,
             "CANDIDATE_INSTRUCTIONS": str(new_instructions), "CANDIDATE_PROMPT": assistant.instructions_version(new_instructions)}

    if instructions:
        model = department_model(departments)
        backends = {m["name"]: m["backend"] for m in load("apps/gateway/routes.yaml")["departments"]["models"]}
        release = load(f"serving/catalog/prod/{backends[model]}.yaml")["model"]
        base |= {"CHANGE": "prompt", "CURRENT_MODEL": model, "CANDIDATE_MODEL": model, "CURRENT_RELEASE": release,
                 "CANDIDATE_RELEASE": release, "CURRENT_SERVED_MODEL": backends[model], "CANDIDATE_SERVED_MODEL": backends[model]}
        return compare(base, directory)

    current, record = candidate_record(catalog[0], files[catalog[0]])
    name, current_name = record["name"], current["name"]
    gateway_name, extra = gateway_model(current_name, record)
    objects = render(record, current_name, directory)
    isolate(objects[-1], record, current_name)
    base |= {"CHANGE": "model", "CURRENT_MODEL": gateway_name, "CURRENT_SERVED_MODEL": current_name, "CURRENT_RELEASE": current["model"],
             "CANDIDATE_MODEL": name, "CANDIDATE_RELEASE": record["model"], "CANDIDATE_GATEWAY_URL": cluster.url(name),
             "CANDIDATE_BODY": json.dumps(extra)}
    try:
        for obj in objects:
            cluster.create(obj)
        wait_ready(cluster, name, timeout, sleep)
        return compare(base, directory)
    # Also on a stop signal: a candidate left behind keeps its GPU.
    finally:
        remove(cluster, [name], sleep)


def stop(number, frame):
    """Argo stops a step with SIGTERM; exiting through Python still runs the removal."""
    # A second signal must not cut the removal short.
    signal.signal(number, signal.SIG_IGN)
    sys.exit(2)


def evaluate(data, cluster, env, timeout=3600, sleep=time.sleep):
    try:
        # A run that was killed could not remove its candidate.
        remove(cluster, [path.stem + SUFFIX for path in sorted((ROOT / "serving" / "catalog" / "prod").glob("*.yaml"))], sleep)
        files = read_data(data)
        with tempfile.TemporaryDirectory() as directory:
            code = run_evaluation(files, cluster, env, pathlib.Path(directory), timeout, sleep)
        return code if code in (0, 1) else 2
    # Other messages may quote the untrusted files or a model answer, so only the type is printed.
    except Exception as error:
        print(f"evaluate: {error if isinstance(error, Rejected) else type(error).__name__}", file=sys.stderr)
        return 2


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("data", type=pathlib.Path, help="directory of candidate data files")
    args = parser.parse_args()
    signal.signal(signal.SIGTERM, stop)
    return evaluate(args.data, Cluster(), dict(os.environ))


if __name__ == "__main__":
    sys.exit(main())
