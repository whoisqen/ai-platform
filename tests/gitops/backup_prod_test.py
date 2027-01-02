#!/usr/bin/env python3
"""Prod values of the backup jobs (004 T020, T021, T023); needs helm, no cluster."""

import os
import pathlib
import shutil
import subprocess
import tempfile
import unittest

import yaml

REPO = pathlib.Path(__file__).resolve().parents[2]
BACKUP = REPO / "platform" / "data" / "backup"
POSTGRES = REPO / "platform" / "data" / "postgres"
# The real storage address is a private value.
STORAGE = "storage.example.invalid"


def render(chart, *values, namespace, extra=None, only=None):
    """Renders the own templates of a chart, so no chart repository is needed."""
    with tempfile.TemporaryDirectory() as directory:
        copy = pathlib.Path(directory) / "chart"
        shutil.copytree(chart, copy, ignore=shutil.ignore_patterns("charts", "Chart.lock"))
        metadata = yaml.safe_load((copy / "Chart.yaml").read_text(encoding="utf-8"))
        metadata.pop("dependencies", None)
        (copy / "Chart.yaml").write_text(yaml.safe_dump(metadata), encoding="utf-8")
        arguments = ["helm", "template", chart.name, str(copy), "--namespace", namespace]
        for name in values:
            arguments += ["--values", str(copy / name)]
        if extra:
            (copy / "extra.yaml").write_text(yaml.safe_dump(extra), encoding="utf-8")
            arguments += ["--values", str(copy / "extra.yaml")]
        if only:
            arguments += ["--show-only", only]
        result = subprocess.run(arguments, capture_output=True, encoding="utf-8", check=False)
    assert result.returncode == 0, result.stderr
    return [d for d in yaml.safe_load_all(result.stdout) if d]


def prod_backup():
    return render(BACKUP, "values.yaml", "values-prod.yaml", namespace="backup")


def prod_postgres():
    return render(POSTGRES, "values.yaml", "values-prod.yaml", namespace="postgres")


def named(documents, kind):
    return {d["metadata"]["name"]: d for d in documents if d["kind"] == kind}


def storage_egress(policy):
    """Returns the (FQDN, port) pairs a Cilium policy opens."""
    return [
        (name["matchName"], port["port"])
        for rule in policy["spec"]["egress"]
        for name in rule.get("toFQDNs", [])
        for entry in rule["toPorts"]
        for port in entry["ports"]
    ]


class Storage(unittest.TestCase):
    def test_every_backup_pod_reaches_the_storage_by_name_only(self):
        policies = {**named(prod_backup(), "CiliumNetworkPolicy"), **named(prod_postgres(), "CiliumNetworkPolicy")}
        selected = {p["spec"]["endpointSelector"]["matchLabels"]["app.kubernetes.io/name"]: p for p in policies.values()}
        self.assertEqual(set(selected), {"openbao-backup", "mongodb-backup", "postgres-backup"})
        for policy in selected.values():
            self.assertEqual(storage_egress(policy), [(STORAGE, "443")])
            # toFQDNs needs the DNS answers to pass the Cilium proxy
            self.assertIn("dns", policy["spec"]["egress"][0]["toPorts"][0]["rules"])

    def test_no_name_renders_no_cilium_policy(self):
        for chart, namespace in ((BACKUP, "backup"), (POSTGRES, "postgres")):
            self.assertEqual(named(render(chart, "values.yaml", namespace=namespace), "CiliumNetworkPolicy"), {})


class Databases(unittest.TestCase):
    def test_every_database_of_a_prod_application_is_dumped(self):
        clusters = set()
        for path in sorted((REPO / "clusters" / "prod" / "apps").glob("*.yaml")):
            source = yaml.safe_load(path.read_text(encoding="utf-8"))["spec"]["source"]
            chart = REPO / source["path"]
            if not any("kind: Cluster\nmetadata" in t.read_text(encoding="utf-8") for t in chart.glob("templates/*.yaml")):
                continue
            documents = render(chart, *source.get("helm", {}).get("valueFiles", ["values.yaml"]), namespace="default")
            clusters |= set(named(documents, "Cluster"))
        self.assertIn("keycloak-db", clusters)
        listed = yaml.safe_load((POSTGRES / "values-prod.yaml").read_text(encoding="utf-8"))["backup"]["databases"]
        self.assertLessEqual(clusters, {d["name"] for d in listed})

    def test_the_chat_database_is_copied_in_prod(self):
        self.assertLessEqual({"mongodb-backup", "mongodb-backup-daily", "mongodb-backup-weekly"},
                             set(named(prod_backup(), "CronJob")))


class Secrets(unittest.TestCase):
    def test_every_secret_of_the_backup_jobs_comes_from_openbao(self):
        found = {}
        for document in (d for d in prod_backup() if d["kind"] == "ExternalSecret"):
            spec = document["spec"]
            self.assertEqual(spec["secretStoreRef"], {"kind": "SecretStore", "name": "openbao"})
            self.assertEqual(spec["refreshInterval"], "1m")
            namespace = document["metadata"].get("namespace", "backup")
            found[(namespace, spec["target"]["name"])] = {
                (item["secretKey"], item["remoteRef"]["key"], item["remoteRef"]["property"]) for item in spec["data"]
            }

        def keys(path, *names):
            return {(name, path, name) for name in names}

        storage = keys("postgres/backup-s3", "endpoint", "bucket", "access-key-id", "secret-access-key")
        self.assertEqual(found, {
            ("backup", "backup-s3"): storage,
            ("backup", "mongodb-backup"): keys("backup/mongodb-backup", "uri"),
            ("postgres", "backup-s3"): storage,
            ("postgres", "keycloak-db-backup"): keys("postgres/keycloak-db-backup", "username", "password"),
        })

    def test_the_dump_role_secret_has_the_type_the_database_expects(self):
        secret = named(prod_backup(), "ExternalSecret")["keycloak-db-backup"]
        self.assertEqual(secret["spec"]["target"]["template"]["type"], "kubernetes.io/basic-auth")

def restore_job():
    documents = render(BACKUP, "values.yaml", namespace="restore-check", only="templates/restore.yaml",
                       extra={"restore": {"enabled": True}, "s3": {"fqdn": STORAGE}})
    (job,) = named(documents, "Job").values()
    return job, documents


class RestoreJob(unittest.TestCase):
    """004 T023: the in-cluster job of the temporary cluster."""

    def test_the_backup_chart_renders_no_restore_job_by_default(self):
        self.assertEqual(named(prod_backup(), "Job"), {})

    def test_it_runs_once_unprivileged_with_pinned_images(self):
        job, _ = restore_job()
        spec = job["spec"]["template"]["spec"]
        self.assertEqual(job["spec"]["backoffLimit"], 0)
        self.assertEqual(spec["restartPolicy"], "Never")
        self.assertFalse(spec["automountServiceAccountToken"])
        self.assertTrue(spec["securityContext"]["runAsNonRoot"])
        for container in spec["initContainers"] + spec["containers"]:
            self.assertRegex(container["image"], "@sha256:[0-9a-f]{64}$")
            self.assertTrue(container["securityContext"]["readOnlyRootFilesystem"])
            self.assertIn("limits", container["resources"])

    def test_it_reads_with_its_own_key(self):
        job, _ = restore_job()
        secrets = {
            variable["valueFrom"]["secretKeyRef"]["name"]
            for container in job["spec"]["template"]["spec"]["initContainers"]
            for variable in container["env"] if "valueFrom" in variable
        }
        self.assertEqual(secrets, {"backup-s3-read"})

    def test_it_reaches_only_dns_and_the_storage(self):
        _, documents = restore_job()
        (deny,) = named(documents, "NetworkPolicy").values()
        self.assertEqual((deny["spec"]["ingress"], deny["spec"]["egress"]), ([], []))
        (policy,) = named(documents, "CiliumNetworkPolicy").values()
        self.assertEqual(storage_egress(policy), [(STORAGE, "443")])

    def run_script(self, step, directory, tools):
        """Runs a container script with stand-ins for the binaries it calls."""
        job, _ = restore_job()
        spec = job["spec"]["template"]["spec"]
        (container,) = [c for c in spec["initContainers"] + spec["containers"] if c["name"] == step]
        binaries = directory / "bin"
        binaries.mkdir()
        for name, body in tools.items():
            (binaries / name).write_text("#!/bin/sh\n" + body + "\n", encoding="utf-8")
            (binaries / name).chmod(0o755)
        script = container["command"][2].replace("/work", str(directory))
        environment = {v["name"]: v.get("value", "x") for v in container["env"]}
        environment["PATH"] = f"{binaries}:{os.environ['PATH']}"
        return subprocess.run(["sh", "-c", script], env=environment, capture_output=True, encoding="utf-8", check=False)

    def test_no_fresh_copy_is_a_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            result = self.run_script("fetch", pathlib.Path(directory), {"rclone": "exit 0"})
        self.assertNotEqual(result.returncode, 0)

    def test_a_broken_checksum_or_restore_is_a_failure(self):
        for tools in ({"sha256sum": "exit 1"}, {"sha256sum": "exit 0", "pg_restore": "exit 1"},
                      {"sha256sum": "exit 0", "pg_restore": "exit 0", "psql": "echo f"}):
            with tempfile.TemporaryDirectory() as directory:
                stubs = {"initdb": "exit 0", "pg_ctl": "exit 0", "createdb": "exit 0", "psql": "echo t", **tools}
                result = self.run_script("restore", pathlib.Path(directory), stubs)
            self.assertNotEqual(result.returncode, 0, tools)

    def test_a_restored_copy_that_passes_the_check_succeeds(self):
        with tempfile.TemporaryDirectory() as directory:
            stubs = {name: "exit 0" for name in ("sha256sum", "initdb", "pg_ctl", "createdb", "pg_restore")}
            result = self.run_script("restore", pathlib.Path(directory), {**stubs, "psql": "echo t"})
        self.assertEqual((result.returncode, result.stdout), (0, "success\n"), result.stderr)


if __name__ == "__main__":
    unittest.main()
