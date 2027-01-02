#!/usr/bin/env python3
"""Daily archive job of the action log (007 T050): the chart in platform/data/audit-archive. Needs helm and PyYAML."""

import pathlib
import subprocess
import unittest

import yaml

CHART = pathlib.Path(__file__).resolve().parents[2] / "platform/data/audit-archive"
IMAGE = "registry.example/mcp-servers@sha256:" + "0" * 64
ON = ["--set", "enabled=true"]
SETTINGS = {"image": IMAGE, "s3.endpoint": "https://storage.example", "s3.bucket": "example-backup",
            "s3.region": "eu-west1"}


def helm(*sets, **changed):
    values = {**SETTINGS, **changed}
    arguments = [a for key, value in values.items() for a in ("--set-string", f"{key}={value}")]
    return subprocess.run(["helm", "template", "audit-archive", str(CHART), "--namespace", "mcp", *ON, *arguments, *sets],
                          capture_output=True, encoding="utf-8")


def render(*sets):
    result = helm(*sets)
    assert result.returncode == 0, result.stderr
    return {d["kind"]: d for d in yaml.safe_load_all(result.stdout) if d}


class CronJobTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.docs = render()
        cls.spec = cls.docs["CronJob"]["spec"]
        cls.pod = cls.spec["jobTemplate"]["spec"]["template"]["spec"]
        (cls.container,) = cls.pod["containers"]
        cls.env = {e["name"]: e for e in cls.container["env"]}

    def test_runs_the_archive_every_day_one_at_a_time(self):
        minute, hour, *rest = self.spec["schedule"].split()
        self.assertTrue(minute.isdigit() and hour.isdigit())
        self.assertEqual(rest, ["*", "*", "*"])
        self.assertEqual(self.spec["concurrencyPolicy"], "Forbid")
        self.assertEqual(self.container["command"], ["/usr/local/bin/audit", "archive"])
        self.assertEqual(self.container["image"], IMAGE)

    def test_the_program_gets_every_setting_it_reads(self):
        source = (CHART.parents[2] / "apps/mcp-servers/cmd/audit/main.go").read_text(encoding="utf-8")
        for name in ("AUDIT_DATABASE_URL", "AUDIT_S3_ENDPOINT", "AUDIT_S3_BUCKET", "AWS_REGION"):
            self.assertIn(f'"{name}"', source)
            self.assertIn(name, self.env)
        self.assertEqual(self.env["AUDIT_S3_BUCKET"]["value"], "example-backup")

    def test_secrets_are_only_referenced(self):
        for name in ("AUDIT_DATABASE_URL", "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"):
            self.assertNotIn("value", self.env[name], name)
            self.assertEqual(self.env[name]["valueFrom"]["secretKeyRef"]["name"], "audit-archive", name)
        self.assertNotIn("Secret", self.docs)

    def test_the_pod_has_no_rights(self):
        self.assertIs(self.pod["automountServiceAccountToken"], False)
        self.assertIs(self.pod["securityContext"]["runAsNonRoot"], True)
        context = self.container["securityContext"]
        self.assertIs(context["allowPrivilegeEscalation"], False)
        self.assertIs(context["readOnlyRootFilesystem"], True)
        self.assertEqual(context["capabilities"], {"drop": ["ALL"]})
        self.assertIn("limits", self.container["resources"])


class SettingsTest(unittest.TestCase):
    def test_off_until_enabled_so_the_defaults_render(self):
        result = subprocess.run(["helm", "template", "audit-archive", str(CHART)], capture_output=True, encoding="utf-8")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([d["kind"] for d in yaml.safe_load_all(result.stdout) if d], ["NetworkPolicy"])

    def test_nothing_is_guessed(self):
        for name in SETTINGS:
            self.assertNotEqual(helm(**{name: ""}).returncode, 0, name)

    def test_the_image_is_pinned_by_digest(self):
        self.assertNotEqual(helm(image="registry.example/mcp-servers:latest").returncode, 0)

    def test_plain_http_storage_is_refused(self):
        self.assertNotEqual(helm(**{"s3.endpoint": "http://storage.example"}).returncode, 0)


class NetworkTest(unittest.TestCase):
    def rules(self, *sets):
        spec = render(*sets)["NetworkPolicy"]["spec"]
        self.assertEqual((spec["policyTypes"], spec["ingress"]), (["Ingress", "Egress"], []))
        return spec["egress"]

    def test_storage_is_closed_until_its_addresses_are_set(self):
        self.assertEqual([[p["port"] for p in rule["ports"]] for rule in self.rules()], [[53, 53], [5432]])
        opened = self.rules("--set", "s3.cidrs={192.0.2.0/24}")[-1]
        self.assertEqual(opened, {"to": [{"ipBlock": {"cidr": "192.0.2.0/24"}}], "ports": [{"protocol": "TCP", "port": 443}]})


if __name__ == "__main__":
    unittest.main()
