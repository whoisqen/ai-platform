#!/usr/bin/env python3
"""Checks with a Trivy policy the access rules of mocked OpenTofu tests, or the JSON of a plan."""

import json
import os
import pathlib
import re
import secrets
import subprocess
import sys
import tempfile

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent.parent
POLICY = HERE / "infra_policy.rego"
RULE_TYPE = "nebius_vpc_v1_security_rule"
DECLARATION = re.compile(rf'^\s*resource\s+"{RULE_TYPE}"\s+"([^"]+)"', re.MULTILINE)
# Tests see only default values, so new variables in rules are forbidden.
# temporary_admin_access has no default rule: the module tests apply it, so the policy reads that rule too.
ALLOWED_VARIABLES = {"vpn_public_ports", "temporary_admin_access"}
RULE_BLOCK = re.compile(
    rf'^[ \t]*(?:locals|resource\s+"{RULE_TYPE}"\s+"[^"]+")\s*\{{.*$', re.M
)
OUTSIDE = re.compile(
    r"(?<![.\w-])(?:var\.[\w-]+|(?:module|data|terraform)\.[\w-]+|[a-z0-9]+_\w+(?=\.[a-z]))"
)


class CheckError(Exception):
    pass


def run(command, **kwargs):
    return subprocess.run(
        command, capture_output=True, text=True, check=False, **kwargs
    )


def evaluate(rules, resource_changes=()):
    """Returns violation messages; a Trivy error is not treated as success."""
    with tempfile.TemporaryDirectory() as tmp:
        work = pathlib.Path(tmp)
        (work / "input").mkdir()
        # Only type, address and actions of a change: its values may be secret.
        changes = [
            {
                "address": c["address"],
                "type": c["type"],
                "actions": c["change"]["actions"],
            }
            for c in resource_changes
        ]
        (work / "input" / "rules.json").write_text(
            json.dumps({"rules": rules, "resource_changes": changes}), encoding="utf-8"
        )
        # cwd outside the repository so that trivy.yaml or .trivyignore cannot disable the check.
        result = run(
            [
                "trivy", "config",
                "--config-check", str(POLICY),
                "--check-namespaces", "user",
                "--skip-check-update",
                "--skip-version-check",
                "--disable-telemetry",
                "--misconfig-scanners", "json",
                "--cache-dir", str(work / "cache"),
                "--format", "json",
                "input",
            ],
            cwd=work,
        )  # fmt: skip
        if result.returncode != 0:
            raise CheckError(f"trivy failed:\n{result.stderr.strip()}")
        results = json.loads(result.stdout).get("Results", [])
    summaries = [r.get("MisconfSummary", {}) for r in results]
    if not sum(s.get("Successes", 0) + s.get("Failures", 0) for s in summaries):
        raise CheckError("trivy did not apply the policy to any file")
    return sorted(
        item["Message"]
        for result in results
        for item in result.get("Misconfigurations", [])
        if item["Status"] == "FAIL"
    )


def declared_rules(directory):
    return {
        name
        for path in [*directory.glob("*.tf"), *directory.glob("*.tofu")]
        for name in DECLARATION.findall(path.read_text(encoding="utf-8"))
    }


def rule_blocks(text):
    for header in RULE_BLOCK.finditer(text):
        if header.group().rstrip().endswith("}"):
            yield header.group()
            continue
        end = re.compile(r"^\}", re.M).search(text, header.end())
        yield text[header.start() : end.end() if end else len(text)]


def outside_references(directory):
    """References from access rules to things that tests with default values do not iterate over."""
    allowed = {f"var.{name}" for name in ALLOWED_VARIABLES}
    allowed.add("nebius_vpc_v1_security_group")
    return {
        reference
        for path in [*directory.glob("*.tf"), *directory.glob("*.tofu")]
        for block in rule_blocks(path.read_text(encoding="utf-8"))
        for reference in OUTSIDE.findall(block)
    } - allowed


def test_directories(infra):
    found = set()
    for path in infra.rglob("*.tftest.hcl"):
        if ".terraform" not in path.parts:
            parent = path.parent
            found.add(parent.parent if parent.name == "tests" else parent)
    return sorted(d for d in found if any(p.suffix in (".tf", ".tofu") for p in d.glob("*")))


def resources(module):
    yield from module.get("resources", [])
    for child in module.get("child_modules", []):
        yield from resources(child)


def test_environment(data_dir):
    env = dict(os.environ)
    env["TF_DATA_DIR"] = str(data_dir)
    env.setdefault("TF_PLUGIN_CACHE_DIR", str(ROOT / ".local" / "tofu-plugins"))
    pathlib.Path(env["TF_PLUGIN_CACHE_DIR"]).mkdir(parents=True, exist_ok=True)
    # Environments require state encryption: a throwaway key, never the real one.
    env["TF_ENCRYPTION"] = (
        'key_provider "pbkdf2" "test" { '
        f'passphrase = "{secrets.token_hex(24)}" }}\n'
        'method "aes_gcm" "test" { keys = key_provider.pbkdf2.test }\n'
        "state { method = method.aes_gcm.test }\n"
        "plan { method = method.aes_gcm.test }\n"
        "remote_state_data_sources {\n"
        "  default { method = method.aes_gcm.test }\n"
        "}\n"
    )
    return env


def applied_rules(directory, label):
    """Rules from the state of every run with command = apply; the state itself is never logged."""
    with tempfile.TemporaryDirectory() as tmp:
        env = test_environment(pathlib.Path(tmp))
        tofu = ["tofu", f"-chdir={directory}"]
        result = run(
            [*tofu, "init", "-backend=false", "-input=false", "-lockfile=readonly", "-no-color"],
            env=env,
        )  # fmt: skip
        if result.returncode != 0:
            raise CheckError(f"{label}: tofu init:\n{result.stderr.strip()}")
        result = run([*tofu, "test", "-json", "-verbose"], env=env)
    events = [json.loads(line) for line in result.stdout.splitlines()]
    errors = []
    if result.returncode != 0:
        # Error headers only: details may contain plan values.
        summaries = {
            e["diagnostic"]["summary"]
            for e in events
            if e.get("type") == "diagnostic" and e["diagnostic"]["severity"] == "error"
        }
        errors.append(f"{label}: tofu test failed: {'; '.join(sorted(summaries))}")
    found = {}
    for event in events:
        if event.get("type") != "test_state":
            continue
        root = event["test_state"].get("values", {}).get("root_module", {})
        for resource in resources(root):
            if resource["type"] == RULE_TYPE and resource["mode"] == "managed":
                values = resource["values"]
                key = (resource["address"], json.dumps(values, sort_keys=True))
                found[key] = {
                    "address": f"{label} {resource['address']}",
                    "name": resource["name"],
                    "values": values,
                }
    return list(found.values()), errors


def check(infra):
    directories = test_directories(infra)
    problems, rules = [], []
    for directory in sorted(
        {p.parent for p in infra.rglob("*") if p.suffix in (".tf", ".tofu")}
    ):
        if ".terraform" in directory.parts or not declared_rules(directory):
            continue
        label = directory.relative_to(infra)
        for reference in sorted(outside_references(directory)):
            problems.append(f"{label}: access rules depend on {reference}")
        if directory not in directories:
            problems.append(f"{label}: access rules without OpenTofu tests")
    for directory in directories:
        label = str(directory.relative_to(infra))
        found, errors = applied_rules(directory, label)
        problems += errors
        for name in sorted(declared_rules(directory) - {r["name"] for r in found}):
            problems.append(
                f"{label}: {RULE_TYPE}.{name} is not created in any test with apply"
            )
        rules += found
    if not rules and not problems:
        raise CheckError(f"no access rules found in {infra}")
    return problems + (evaluate(rules) if rules else []), len(rules)


def check_plan(path):
    """Violations of one plan, given as the output of `tofu show -json <planfile>`."""
    plan = json.loads(path.read_text(encoding="utf-8"))
    # A state also has format_version; only a plan has planned_values.
    if not isinstance(plan, dict) or "planned_values" not in plan:
        raise CheckError(f"{path.name} is not the JSON of an OpenTofu plan")
    return evaluate([], plan.get("resource_changes", []))


def report(problems, passed):
    for problem in problems:
        print(problem)
    if problems:
        print(f"Violations: {len(problems)}")
        return 1
    print(f"Policies passed: {passed}")
    return 0


def main():
    if sys.argv[1:2] == ["--plan"]:
        if len(sys.argv) != 3:
            print("Policy check did not run: usage: infra_policy.py --plan <plan.json>")
            return 1
        try:
            problems = check_plan(pathlib.Path(sys.argv[2]))
        except (OSError, CheckError, json.JSONDecodeError) as error:
            print(f"Policy check did not run: {error}")
            return 1
        return report(problems, "checked the plan")
    infra = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else ROOT / "infra").resolve()
    try:
        problems, count = check(infra)
    except (OSError, CheckError, json.JSONDecodeError) as error:
        print(f"Policy check did not run: {error}")
        return 1
    return report(problems, f"checked {count} access rule states")


if __name__ == "__main__":
    sys.exit(main())
