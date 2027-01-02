#!/usr/bin/env python3
"""Logical PostgreSQL backups (004 T020): offline render, policies and script behaviour."""

import copy
import os
import pathlib
import shutil
import subprocess
import tempfile
import unittest

import yaml

REPO = pathlib.Path(__file__).resolve().parents[2]
CHART = REPO / "platform" / "data" / "postgres"
POLICIES = [
    "policies/images/public-images.yaml",
    "policies/pods/disallow-privileges.yaml",
    "policies/pods/require-limits.yaml",
    "policies/pods/require-non-root.yaml",
    "policies/secrets/secrets-in-env.yaml",
]
SAMPLE = {
    "backup": {
        "databases": [{"name": "example-db", "database": "example", "secretName": "example-db-app"}],
        "s3": {"cidrs": ["192.0.2.10/32"], "port": 8333},
    }
}


def render(values=None):
    """Renders a copy without the operator dependency, so no chart repository is needed."""
    with tempfile.TemporaryDirectory() as directory:
        copy = pathlib.Path(directory) / "chart"
        shutil.copytree(CHART, copy, ignore=shutil.ignore_patterns("charts", "Chart.lock"))
        metadata = yaml.safe_load((copy / "Chart.yaml").read_text(encoding="utf-8"))
        metadata.pop("dependencies")
        (copy / "Chart.yaml").write_text(yaml.safe_dump(metadata), encoding="utf-8")
        extra = pathlib.Path(directory) / "extra.yaml"
        extra.write_text(yaml.safe_dump(values or {}), encoding="utf-8")
        result = subprocess.run(
            ["helm", "template", "postgres", str(copy), "--namespace", "postgres", "--values", str(extra)],
            capture_output=True, encoding="utf-8", check=False,
        )
    if result.returncode:
        raise AssertionError(result.stderr)
    return [doc for doc in yaml.safe_load_all(result.stdout) if doc]


def cronjobs(docs):
    return {d["metadata"]["name"]: d for d in docs if d["kind"] == "CronJob"}


def pod(cronjob):
    return cronjob["spec"]["jobTemplate"]["spec"]["template"]


def containers(cronjob):
    spec = pod(cronjob)["spec"]
    return spec["initContainers"] + spec["containers"]


class RenderTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.docs = render(SAMPLE)
        cls.jobs = cronjobs(cls.docs)

    def test_nothing_is_added_without_databases(self):
        self.assertEqual([d["kind"] for d in render()], ["NetworkPolicy"])

    def test_three_schedules_match_the_backup_alert_names(self):
        self.assertEqual(
            {name: job["spec"]["schedule"] for name, job in self.jobs.items()},
            {
                "example-db-backup": "0 */6 * * *",
                "example-db-backup-daily": "30 1 * * *",
                "example-db-backup-weekly": "30 2 * * 0",
            },
        )

    def test_each_schedule_writes_to_its_retention_prefix(self):
        for name, prefix in (("", "6h"), ("-daily", "daily"), ("-weekly", "weekly")):
            (upload,) = pod(self.jobs[f"example-db-backup{name}"])["spec"]["containers"]
            env = {e["name"]: e.get("value") for e in upload["env"]}
            self.assertEqual(env["PREFIX"], f"{prefix}/postgres/example-db")

    def test_jobs_do_not_overlap_and_are_bounded(self):
        for job in self.jobs.values():
            self.assertEqual(job["spec"]["concurrencyPolicy"], "Forbid")
            self.assertGreater(job["spec"]["jobTemplate"]["spec"]["activeDeadlineSeconds"], 0)
            (scratch,) = pod(job)["spec"]["volumes"]
            self.assertIn("sizeLimit", scratch["emptyDir"])

    def test_pods_are_unprivileged_pinned_and_without_an_api_token(self):
        for job in self.jobs.values():
            spec = pod(job)["spec"]
            self.assertIs(spec["automountServiceAccountToken"], False)
            self.assertIs(spec["securityContext"]["runAsNonRoot"], True)
            for container in containers(job):
                self.assertRegex(container["image"], r"@sha256:[0-9a-f]{64}$")
                self.assertIs(container["securityContext"]["readOnlyRootFilesystem"], True)
                self.assertEqual(container["securityContext"]["capabilities"], {"drop": ["ALL"]})

    def test_credentials_come_only_from_secrets(self):
        for job in self.jobs.values():
            for container in containers(job):
                for entry in container["env"]:
                    if any(word in entry["name"] for word in ("PASSWORD", "PGUSER", "KEY", "ENDPOINT", "BUCKET")):
                        self.assertIn("secretKeyRef", entry.get("valueFrom", {}), entry["name"])
        self.assertFalse([d for d in self.docs if d["kind"] == "Secret"])

    def test_no_write_ahead_log_archive(self):
        text = yaml.safe_dump(self.docs)
        for word in ("archive_command", "barmanObjectStore", "pg_basebackup", "pg_receivewal"):
            self.assertNotIn(word, text)

    def test_backup_pods_reach_only_dns_databases_and_storage(self):
        (policy,) = [d for d in self.docs if d["kind"] == "NetworkPolicy" and d["metadata"]["name"] == "postgres-backup"]
        spec = policy["spec"]
        labels = pod(self.jobs["example-db-backup"])["metadata"]["labels"]
        self.assertLessEqual(spec["podSelector"]["matchLabels"].items(), labels.items())
        self.assertEqual(spec["policyTypes"], ["Ingress", "Egress"])
        self.assertEqual(spec["ingress"], [])
        ports = [sorted({p["port"] for p in rule["ports"]}) for rule in spec["egress"]]
        self.assertEqual(ports, [[53], [5432], [8333]])
        self.assertEqual(spec["egress"][2]["to"], [{"ipBlock": {"cidr": "192.0.2.10/32"}}])

    def test_storage_is_closed_until_an_address_is_given(self):
        docs = render({"backup": {"databases": SAMPLE["backup"]["databases"]}})
        (policy,) = [d for d in docs if d["kind"] == "NetworkPolicy" and d["metadata"]["name"] == "postgres-backup"]
        self.assertEqual(len(policy["spec"]["egress"]), 2)

    def test_cluster_policies_accept_the_pods(self):
        pods = [
            {"apiVersion": "v1", "kind": "Pod", "metadata": {"name": name, "namespace": "postgres"},
             "spec": pod(job)["spec"]}
            for name, job in self.jobs.items()
        ]
        self.assertTrue(pods)
        with tempfile.TemporaryDirectory() as directory:
            resources = pathlib.Path(directory) / "pods.yaml"
            resources.write_text(yaml.safe_dump_all(pods), encoding="utf-8")
            result = subprocess.run(
                ["kyverno", "apply", *(str(REPO / p) for p in POLICIES), "--resource", str(resources)],
                capture_output=True, encoding="utf-8", check=False,
            )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(f"pass: {len(POLICIES) * len(pods)}, fail: 0", result.stdout)


class DumpImageTest(unittest.TestCase):
    def test_a_database_can_override_the_dump_image(self):
        sample = copy.deepcopy(SAMPLE)
        sample["backup"]["databases"][0]["image"] = "example.test/pg:1@sha256:" + "0" * 64
        (dump,) = pod(cronjobs(render(sample))["example-db-backup"])["spec"]["initContainers"]
        self.assertEqual(dump["image"], sample["backup"]["databases"][0]["image"])


class DatabasesTest(unittest.TestCase):
    """Reads the files directly, so it runs without helm."""

    def load(self, path):
        return yaml.safe_load((REPO / "platform" / path).read_text(encoding="utf-8"))

    def test_the_keycloak_database_is_backed_up_in_prod(self):
        keycloak = self.load("security/keycloak/values.yaml")
        (entry,) = self.load("data/postgres/values-prod.yaml")["backup"]["databases"]
        self.assertEqual(entry["name"], keycloak["database"]["name"])
        # never the owner of the database: the dump logs in with its own role
        self.assertNotEqual(entry["secretName"], keycloak["secrets"]["database"])
        template = (CHART.parents[1] / "security" / "keycloak" / "templates" / "database.yaml").read_text("utf-8")
        self.assertIn(f"database: {entry['database']}\n", template)
        self.assertLessEqual(len(f"{entry['name']}-backup-weekly"), 52)

    def test_the_prod_application_loads_the_database_list(self):
        text = (REPO / "clusters" / "prod" / "apps" / "postgres.yaml").read_text(encoding="utf-8")
        (source, private) = yaml.safe_load(text)["spec"]["sources"]
        self.assertEqual(private["ref"], "private")
        self.assertEqual(source.get("helm", {}).get("valueFiles"),
                         ["values.yaml", "values-prod.yaml", "$private/clusters/prod/postgres.yaml"])

    def test_the_keycloak_dump_uses_the_image_of_its_server(self):
        # Output of a newer pg_dump is not guaranteed to restore into an older major version.
        keycloak = self.load("security/keycloak/values.yaml")
        (entry,) = self.load("data/postgres/values-prod.yaml")["backup"]["databases"]
        self.assertEqual(entry.get("image"), keycloak["database"]["image"])

    def cluster(self, *values):
        chart = REPO / "platform" / "security" / "keycloak"
        command = ["helm", "template", "keycloak", str(chart), "--namespace", "keycloak"]
        for name in values:
            command += ["-f", str(chart / name)]
        out = subprocess.run(command, capture_output=True, encoding="utf-8", check=True).stdout
        (cluster,) = [d for d in yaml.safe_load_all(out) if d and d["kind"] == "Cluster"]
        return cluster["spec"]

    def test_the_keycloak_dump_logs_in_with_a_read_only_role(self):
        (entry,) = self.load("data/postgres/values-prod.yaml")["backup"]["databases"]
        (role,) = self.cluster("values-prod.yaml")["managed"]["roles"]
        # exactly these keys: no superuser, createdb, createrole, replication or bypassrls
        self.assertEqual(role, {
            "name": "keycloak_backup", "ensure": "present", "login": True, "inRoles": ["pg_read_all_data"],
            "passwordSecret": {"name": entry["secretName"]},
        })

    def test_profiles_without_backups_declare_no_backup_role(self):
        for profile in ("local", "local-lite", "ci"):
            with self.subTest(profile):
                self.assertNotIn("managed", self.cluster(f"values-{profile}.yaml"))

    def test_the_keycloak_database_accepts_the_backup_pods(self):
        text = (REPO / "platform" / "security" / "keycloak" / "network-policy.yaml").read_text(encoding="utf-8")
        (policy,) = [d for d in yaml.safe_load_all(text) if d["metadata"]["name"] == "keycloak-db"]
        # A peer without namespaceSelector means the namespace of the policy, where the CronJobs run.
        rule = {
            "from": [{"podSelector": {"matchLabels": {"app.kubernetes.io/name": "postgres-backup"}}}],
            "ports": [{"protocol": "TCP", "port": 5432}],
        }
        self.assertIn(rule, policy["spec"]["ingress"])


class ScriptTest(unittest.TestCase):
    """Runs the rendered shell with fake tools."""

    def run_script(self, container, tools, work):
        for name, body in tools.items():
            tool = work / name
            tool.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
            tool.chmod(0o755)
        script = container["command"][-1].replace("/work", str(work / "out"))
        env = {"PATH": f"{work}:{os.environ['PATH']}", "PREFIX": "6h/postgres/example-db", "BUCKET": "example"}
        return subprocess.run(["sh", "-c", script], env=env, capture_output=True, encoding="utf-8", check=False)

    def setUp(self):
        self.job = cronjobs(render(SAMPLE))["example-db-backup"]
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.work = pathlib.Path(directory.name)
        (self.work / "out").mkdir()

    def test_dump_is_stored_with_its_checksum(self):
        (dump,) = pod(self.job)["spec"]["initContainers"]
        fake = 'for a in "$@"; do case "$a" in --file=*) echo data > "${a#--file=}";; esac; done'
        result = self.run_script(dump, {"pg_dump": fake}, self.work)
        self.assertEqual(result.returncode, 0, result.stderr)
        (file,) = (self.work / "out").glob("*.dump")
        check = subprocess.run(["sha256sum", "-c", f"{file.name}.sha256"], cwd=file.parent, capture_output=True)
        self.assertEqual(check.returncode, 0)

    def test_failed_dump_fails_the_pod_before_any_upload(self):
        (dump,) = pod(self.job)["spec"]["initContainers"]
        result = self.run_script(dump, {"pg_dump": "exit 1"}, self.work)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(list((self.work / "out").glob("*.sha256")), [])

    def test_upload_never_reads_lists_or_deletes(self):
        (upload,) = pod(self.job)["spec"]["containers"]
        result = self.run_script(upload, {"rclone": 'echo "$@"'}, self.work)
        self.assertEqual(result.returncode, 0, result.stderr)
        args = result.stdout.split()
        self.assertEqual(args[0], "copy")
        self.assertIn(":s3:example/6h/postgres/example-db", args)
        for flag in ("--no-check-dest", "--no-traverse", "--s3-no-check-bucket", "--s3-no-head", "--s3-no-head-object"):
            self.assertIn(flag, args)

    def test_failed_upload_fails_the_pod(self):
        (upload,) = pod(self.job)["spec"]["containers"]
        self.assertNotEqual(self.run_script(upload, {"rclone": "exit 1"}, self.work).returncode, 0)


if __name__ == "__main__":
    unittest.main()
