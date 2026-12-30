import json
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent.parent
SCRIPT = HERE / "infra_policy.py"

sys.path.insert(0, str(HERE))
import infra_policy  # noqa: E402


def rule(access="ALLOW", protocol="TCP", cidrs=("0.0.0.0/0",), ports=(5432,), sg=None):
    ingress = {
        "source_cidrs": None if cidrs is None else list(cidrs),
        "source_security_group_id": sg,
        "destination_ports": None if ports is None else list(ports),
    }
    return {"access": access, "protocol": protocol, "ingress": ingress, "egress": None}


ALLOWED = {
    "vpn_https": rule(ports=(443,)),
    "vpn_stun": rule(protocol="UDP", ports=(3478,)),
    "between_nodes": rule(protocol="ANY", cidrs=None, ports=None, sg="sg-nodes"),
    "database_from_private_network": rule(cidrs=("10.10.0.0/16",)),
    "database_from_group": rule(cidrs=None, sg="sg-nodes"),
    "deny_database": rule(access="DENY"),
    "public_ping": rule(protocol="ICMP", ports=None),
    "egress": {"access": "ALLOW", "protocol": "TCP", "ingress": None, "egress": {}},
}

DENIED = {
    "database_ipv4": rule(),
    "database_ipv6": rule(cidrs=("::/0",)),
    "database_half_of_internet": rule(cidrs=("128.0.0.0/1",)),
    "database_public_host": rule(cidrs=("10.0.0.0/8", "203.0.113.7/32")),
    "database_no_source": rule(cidrs=None),
    "database_empty_source": rule(cidrs=()),
    "database_beside_https": rule(ports=(443, 6379)),
    "all_ports_null": rule(ports=None),
    "all_ports_empty": rule(protocol="ANY", ports=()),
    "public_cidr_beside_group": rule(sg="sg-nodes"),
}


class PolicyTest(unittest.TestCase):
    def test_allowed_and_denied_examples(self):
        rules = [
            {"address": name, "values": values}
            for name, values in {**ALLOWED, **DENIED}.items()
        ]
        messages = infra_policy.evaluate(rules)
        denied = {message.split(":")[0] for message in messages}
        self.assertEqual(denied, set(DENIED), messages)


def change(
    actions, kind="keycloak_realm", address="module.keycloak.keycloak_realm.this"
):
    return {
        "address": address,
        "mode": "managed",
        "type": kind,
        "change": {"actions": actions, "before": {"realm": "platform"}, "after": None},
    }


class RealmPolicyTest(unittest.TestCase):
    def test_realm_delete_and_replace_are_denied(self):
        for actions in (["delete"], ["delete", "create"], ["create", "delete"]):
            with self.subTest(actions=actions):
                messages = infra_policy.evaluate([], [change(actions)])
                self.assertEqual(len(messages), 1, messages)
                self.assertTrue(
                    messages[0].startswith("module.keycloak.keycloak_realm.this:")
                )

    def test_other_changes_are_allowed(self):
        changes = [
            change([action]) for action in ("create", "update", "no-op", "forget")
        ]
        changes.append(change(["delete"], "keycloak_group", "keycloak_group.this"))
        self.assertEqual(infra_policy.evaluate([], changes), [])


class PlanCommandTest(unittest.TestCase):
    def run_plan(self, plan):
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp) / "plan.json"
            path.write_text(json.dumps(plan), encoding="utf-8")
            return subprocess.run(
                [sys.executable, str(SCRIPT), "--plan", str(path)],
                capture_output=True,
                text=True,
                check=False,
            )

    def test_plan_that_replaces_the_realm_blocks(self):
        plan = {
            "format_version": "1.2",
            "planned_values": {},
            "resource_changes": [change(["delete", "create"])],
        }
        result = self.run_plan(plan)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("module.keycloak.keycloak_realm.this", result.stdout)
        self.assertNotIn("platform", result.stdout)

    def test_plan_without_realm_deletion_passes(self):
        empty = {"format_version": "1.2", "planned_values": {}}
        for plan in (empty, {**empty, "resource_changes": [change(["update"])]}):
            result = self.run_plan(plan)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_file_that_is_not_a_plan_is_an_error(self):
        state = {"format_version": "1.0", "terraform_version": "1.11.0", "values": {}}
        for plan in ({}, [], {"format_version": "1.2"}, state):
            result = self.run_plan(plan)
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            self.assertIn("did not run", result.stdout)


class TestDirectoriesTest(unittest.TestCase):
    def test_directory_with_only_tests_is_not_a_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            infra = pathlib.Path(tmp)
            for name in ("envs/prod", "envs/prod/services", "modules/tofu_only"):
                (infra / name / "tests").mkdir(parents=True)
                (infra / name / "tests" / "a.tftest.hcl").touch()
            (infra / "envs" / "prod" / "services" / "main.tf").touch()
            (infra / "modules" / "tofu_only" / "main.tofu").touch()
            self.assertEqual(
                infra_policy.test_directories(infra),
                [infra / "envs" / "prod" / "services", infra / "modules" / "tofu_only"],
            )


class CommandTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.infra = pathlib.Path(tmp.name)
        self.module = self.infra / "modules" / "network"
        shutil.copytree(
            ROOT / "infra" / "modules" / "network",
            self.module,
            ignore=shutil.ignore_patterns(".terraform"),
        )

    def add_rule(self, line):
        main = self.module / "main.tf"
        text = main.read_text(encoding="utf-8")
        self.assertIn("  rules = {\n", text)
        main.write_text(
            text.replace("  rules = {\n", f"  rules = {{\n    {line}\n"),
            encoding="utf-8",
        )

    def add_flag(self):
        (self.module / "flag.tf").write_text(
            'variable "open_db" {\n  type    = bool\n  default = false\n}\n',
            encoding="utf-8",
        )

    def edit_main(self, old, new):
        main = self.module / "main.tf"
        text = main.read_text(encoding="utf-8")
        self.assertIn(old, text)
        main.write_text(text.replace(old, new, 1), encoding="utf-8")

    def assert_variable_blocks(self):
        result = self.run_script()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("var.open_db", result.stdout)

    def test_database_rule_behind_disabled_flag_blocks(self):
        self.add_flag()
        self.edit_main("  rules = {\n", "  rules = merge(var.open_db ? { db_open = {\n"
            '    group = "nodes", direction = "ingress", protocol = "TCP",\n'
            "    ports = [5432], cidrs = local.anywhere, peer = null\n"
            "  } } : {}, {\n")  # fmt: skip
        self.edit_main("peer = null }\n  }\n", "peer = null }\n  })\n")
        self.assert_variable_blocks()

    def test_database_port_behind_disabled_flag_blocks(self):
        self.add_flag()
        self.edit_main("ports = [123]", "ports = var.open_db ? [5432] : [123]")
        self.assert_variable_blocks()

    def test_flag_inside_rule_resource_blocks(self):
        self.add_flag()
        self.edit_main(
            "for_each = local.rules",
            "for_each = { for k, v in local.rules : k => v "
            'if var.open_db || k != "nodes_ntp_out" }',
        )
        self.assert_variable_blocks()

    def run_script(self):
        return subprocess.run(
            [sys.executable, str(SCRIPT), str(self.infra)],
            capture_output=True,
            text=True,
            check=False,
        )

    def test_current_network_module_passes(self):
        result = self.run_script()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_public_database_port_blocks(self):
        self.add_rule(
            'db_open = { group = "nodes", direction = "ingress", protocol = "TCP", '
            "ports = [5432], cidrs = local.anywhere, peer = null }"
        )
        result = self.run_script()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn('nebius_vpc_v1_security_rule.this["db_open"]', result.stdout)
        self.assertIn("5432", result.stdout)

    def test_rule_that_tests_never_create_blocks(self):
        (self.module / "extra.tf").write_text(
            'resource "nebius_vpc_v1_security_rule" "hidden" {\n'
            "  count     = 0\n"
            "  parent_id = nebius_vpc_v1_security_group.nodes.id\n"
            '  access    = "ALLOW"\n'
            '  protocol  = "TCP"\n'
            "}\n",
            encoding="utf-8",
        )
        result = self.run_script()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("hidden", result.stdout)

    def test_rules_without_tests_block(self):
        shutil.rmtree(self.module / "tests")
        result = self.run_script()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("modules/network", result.stdout)

    def test_nothing_to_check_is_an_error(self):
        shutil.rmtree(self.module)
        self.assertEqual(self.run_script().returncode, 1)


if __name__ == "__main__":
    unittest.main()
