#!/usr/bin/env python3
"""Перевіряє політикою Trivy правила доступу, які створюють тести OpenTofu з імітацією."""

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
# Тести бачать лише типові значення, тому нові змінні в правилах заборонені.
ALLOWED_VARIABLES = {"vpn_public_ports"}
RULE_BLOCK = re.compile(rf'^[ \t]*(?:locals|resource\s+"{RULE_TYPE}"\s+"[^"]+")\s*\{{.*$', re.M)
OUTSIDE = re.compile(
    r"(?<![.\w-])(?:var\.[\w-]+|(?:module|data|terraform)\.[\w-]+|[a-z0-9]+_\w+(?=\.[a-z]))"
)


class CheckError(Exception):
    pass


def run(command, **kwargs):
    return subprocess.run(command, capture_output=True, text=True, check=False, **kwargs)


def evaluate(rules):
    """Повертає повідомлення про порушення; помилка Trivy не вважається успіхом."""
    with tempfile.TemporaryDirectory() as tmp:
        work = pathlib.Path(tmp)
        (work / "input").mkdir()
        (work / "input" / "rules.json").write_text(
            json.dumps({"rules": rules}), encoding="utf-8"
        )
        # cwd поза репозиторієм, щоб trivy.yaml чи .trivyignore не вимкнули перевірку.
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
            raise CheckError(f"trivy завершився з помилкою:\n{result.stderr.strip()}")
        results = json.loads(result.stdout).get("Results", [])
    summaries = [r.get("MisconfSummary", {}) for r in results]
    if not sum(s.get("Successes", 0) + s.get("Failures", 0) for s in summaries):
        raise CheckError("trivy не застосував політику до жодного файлу")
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
    """Посилання з правил доступу на те, що тести з типовими значеннями не перебирають."""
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
    return sorted(found)


def resources(module):
    yield from module.get("resources", [])
    for child in module.get("child_modules", []):
        yield from resources(child)


def test_environment(data_dir):
    env = dict(os.environ)
    env["TF_DATA_DIR"] = str(data_dir)
    env.setdefault("TF_PLUGIN_CACHE_DIR", str(ROOT / ".local" / "tofu-plugins"))
    pathlib.Path(env["TF_PLUGIN_CACHE_DIR"]).mkdir(parents=True, exist_ok=True)
    # Середовища вимагають шифрування стану: ключ одноразовий, справжній не береться.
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
    """Правила зі стану кожного run з command = apply; сам стан у журнал не потрапляє."""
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
        # Лише заголовки помилок: подробиці можуть містити значення плану.
        summaries = {
            e["diagnostic"]["summary"]
            for e in events
            if e.get("type") == "diagnostic" and e["diagnostic"]["severity"] == "error"
        }
        errors.append(f"{label}: tofu test не пройшов: {'; '.join(sorted(summaries))}")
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
            problems.append(f"{label}: правила доступу залежать від {reference}")
        if directory not in directories:
            problems.append(f"{label}: правила доступу без тестів OpenTofu")
    for directory in directories:
        label = str(directory.relative_to(infra))
        found, errors = applied_rules(directory, label)
        problems += errors
        for name in sorted(declared_rules(directory) - {r["name"] for r in found}):
            problems.append(
                f"{label}: {RULE_TYPE}.{name} не створюється в жодному тесті з apply"
            )
        rules += found
    if not rules and not problems:
        raise CheckError(f"у {infra} не знайдено жодного правила доступу")
    return problems + (evaluate(rules) if rules else []), len(rules)


def main():
    infra = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else ROOT / "infra").resolve()
    try:
        problems, count = check(infra)
    except (OSError, CheckError, json.JSONDecodeError) as error:
        print(f"Перевірку політик не виконано: {error}")
        return 1
    for problem in problems:
        print(problem)
    if problems:
        print(f"Порушень: {len(problems)}")
        return 1
    print(f"Політики виконано: перевірено {count} станів правил доступу")
    return 0


if __name__ == "__main__":
    sys.exit(main())
