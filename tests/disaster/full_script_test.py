"""Checks full_test.sh in a throwaway copy of the repository with fake tools and scripts; no cluster."""

import base64
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest

SCRIPT = pathlib.Path(__file__).resolve().parent / "full_test.sh"
STEPS = ["preflight", "control-records", "backup", "verify-copy", "delete", "recreate", "restore", "compare", "services"]

# One fake for every tool: state lives in FAKE_DIR, every change is appended to FAKE_DIR/events.
FAKE = textwrap.dedent("""\
    #!__PYTHON__
    import base64, hashlib, json, os, pathlib, secrets, sys, urllib.parse

    fake = pathlib.Path(os.environ["FAKE_DIR"])
    flags = os.environ
    name, args = pathlib.Path(sys.argv[0]).name, sys.argv[1:]
    line = " ".join(args)
    kv_file = fake / "kv.json"

    def event(text):
        with (fake / "events").open("a") as out:
            out.write(text + "\\n")

    def kv():
        return json.loads(kv_file.read_text())

    def fresh_kv():
        users = ["keycloak-db", "keycloak-admin", "user-test-developers", "user-test-hr"]
        kv_file.write_text(json.dumps({f"local/{u}": secrets.token_hex(16) for u in users}))

    if name == "git":
        print(flags.get("FAKE_GIT_STATUS", ""), end="")
    elif name == "docker":
        if args[:1] != ["info"]:
            event("docker " + line)
        sys.exit(int(flags.get("FAKE_DOCKER_STATUS", "0")))
    elif name in ("talosctl", "helm"):
        pass
    elif name == "s3.sh":
        print("127.0.0.1:12345")
    elif name == "down.sh":
        event("down " + flags.get("AIP_CLUSTER", ""))
        kv_file.unlink()
        (fake / "repo/.local" / flags["AIP_CLUSTER"] / "kubeconfig").unlink()
    elif name == "up.sh":
        event("up " + flags.get("AIP_CLUSTER", ""))
        if flags.get("FAKE_UP_STATUS"):
            sys.exit(int(flags["FAKE_UP_STATUS"]))
        (fake / "repo/.local" / flags["AIP_CLUSTER"] / "kubeconfig").write_text("new")
        fresh_kv()
    elif name == "curl":
        config = sys.stdin.read()
        assert "reader-key:reader-secret" in config, "only the reader key may be used"
        url = urllib.parse.urlsplit(args[-1])
        store = fake / "s3"
        query = urllib.parse.parse_qs(url.query)
        if "list-type" in query:
            keys = sorted(str(p.relative_to(store)) for p in store.rglob("*") if p.is_file())
            if flags.get("FAKE_S3_EMPTY"):
                keys = []
            print("<ListBucketResult>" + "".join(f"<Key>{k}</Key>" for k in keys) + "</ListBucketResult>")
        else:
            key = url.path.split("/", 2)[2]
            data = (store / key).read_bytes()
            after = "down " in (fake / "events").read_text()
            if key.endswith(".snap") and (flags.get("FAKE_CORRUPT") or (after and flags.get("FAKE_CORRUPT_AFTER"))):
                data += b"x"
            pathlib.Path(args[args.index("-o") + 1]).write_bytes(data)
    elif name == "kubectl":
        if args[:1] == ["--kubeconfig"]:
            args = args[2:]
            line = " ".join(args)
        if line == "config current-context":
            print(flags.get("FAKE_CONTEXT", "admin@ai-platform-local"))
        elif "get cronjob openbao-backup" in line:
            print(flags.get("FAKE_CRONJOB", "cronjob.batch/openbao-backup"))
        elif "get secret openbao-unseal" in line:
            print(flags.get("FAKE_UNSEAL_SECRET", base64.b64encode(b"k" * 32).decode()), end="")
        elif "get secret backup-s3" in line:
            print(flags.get("FAKE_S3_SECRET", "secret/backup-s3"))
        elif "get clusters.postgresql.cnpg.io" in line:
            print(flags.get("FAKE_CNPG", ""), end="")
        elif "get statefulset librechat-mongodb" in line:
            print(flags.get("FAKE_MONGO", ""), end="")
        elif "get externalsecrets" in line:
            pass
        elif "get pod openbao-0" in line:
            print("True", end="")
        elif " wait " in f" {line} ":
            if "job/" in line:
                sys.exit(int(flags.get("FAKE_JOB_STATUS", "0")))
            if "applications" in line and flags.get("FAKE_APPS_AFTER") and (fake / "events").exists():
                sys.exit(1)
        elif "create job" in line:
            job = args[-1]
            event("backup " + job)
            if not flags.get("FAKE_JOB_STATUS"):
                folder = fake / "s3/openbao"
                folder.mkdir(parents=True, exist_ok=True)
                snap = folder / f"20260101T000000Z-{job}-abcde.snap"
                snap.write_bytes(kv_file.read_bytes())
                digest = hashlib.sha256(snap.read_bytes()).hexdigest()
                pathlib.Path(f"{snap}.sha256").write_text(f"{digest}  {snap.name}\\n")
        elif "create token" in line:
            print("jwt-" + args[args.index("token") + 1])
        elif "auth/kubernetes/login" in line:
            sys.stdin.read()
            print("token-" + line.split("role=")[1].split()[0], end="")
        elif "bao status" in line:
            pass
        elif "bao kv put" in line:
            token, value = sys.stdin.read().split("\\n", 1)
            data = kv()
            data[args[-1]] = value
            kv_file.write_text(json.dumps(data))
        elif "bao kv get" in line:
            sys.stdin.read()
            if args[-1] not in kv():
                sys.exit(2)
            print(kv()[args[-1]], end="")
        elif "snapshot restore" in line:
            token, snapshot = sys.stdin.buffer.read().split(b"\\n", 1)
            assert token == b"token-openbao-restore", token
            event("restore")
            if flags.get("FAKE_RESTORE_STATUS"):
                sys.exit(1)
            if not flags.get("FAKE_RESTORE_NOOP"):
                kv_file.write_bytes(snapshot)
        elif "bao policy write openbao-restore" in line:
            sys.stdin.read()
            event("restore-access added")
        elif "bao delete auth/kubernetes/role/openbao-restore" in line:
            sys.stdin.read()
            event("restore-access removed")
        elif "delete pod openbao-0" in line:
            event("openbao restarted")
        else:
            sys.exit(f"unexpected kubectl {line}")
    """)


class FullTest(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = pathlib.Path(work.name)
        self.repo = self.root / "repo"
        self.bin = self.root / "bin"
        body = FAKE.replace("__PYTHON__", sys.executable)
        for folder, names in ((self.bin, ["kubectl", "curl", "docker", "git", "talosctl", "helm"]),
                              (self.repo / "scripts/local", ["up.sh", "down.sh", "s3.sh"])):
            folder.mkdir(parents=True)
            for name in names:
                (folder / name).write_text(body)
                (folder / name).chmod(0o755)
        (self.repo / "tests/disaster").mkdir(parents=True)
        if SCRIPT.exists():
            shutil.copy(SCRIPT, self.repo / "tests/disaster/full_test.sh")
        apps = self.repo / "clusters/local/apps"
        apps.mkdir(parents=True)
        (apps / "openbao.yaml").write_text("kind: Application\n")
        (apps / "backup.yaml").write_text("kind: Application\n")
        (self.repo / "clusters/local/users.yaml").write_text("users:\n  - username: test-developers\n  - username: test-hr\n")
        files = {
            ".local/openbao/unseal.key": "k" * 32,
            ".local/cache/ai-platform/s3/keys.env": "READER_KEY=reader-key\nREADER_SECRET=reader-secret\n",
            ".local/ai-platform-local/kubeconfig": "old",
        }
        for path, text in files.items():
            (self.repo / path).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / path).write_text(text)
        (self.root / "kv.json").write_text(
            '{"local/keycloak-db":"old-db","local/keycloak-admin":"old-admin",'
            '"local/user-test-developers":"old-dev","local/user-test-hr":"old-hr"}')

    def run_script(self, confirm="ai-platform-local", flags=(), **extra):
        env = {"PATH": f"{self.bin}:{os.environ['PATH']}", "FAKE_DIR": str(self.root),
               "HOME": str(self.root), **extra}
        if confirm is not None:
            env["AIP_DISASTER_CONFIRM"] = confirm
        result = subprocess.run(["bash", *flags, str(self.repo / "tests/disaster/full_test.sh")],
                                env=env, capture_output=True, text=True, timeout=60)
        events = self.root / "events"
        self.events = events.read_text().splitlines() if events.exists() else []
        reports = list((self.repo / ".local/disaster").glob("report-*.txt"))
        self.report = reports[0].read_text() if reports else ""
        return result

    def assert_intact(self, result, message):
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn(message, result.stderr)
        self.assertEqual([e for e in self.events if e.startswith(("down", "up"))], [])
        self.assertTrue((self.repo / ".local/ai-platform-local/kubeconfig").exists())

    def test_refuses_without_confirmation(self):
        self.assert_intact(self.run_script(confirm=None), "AIP_DISASTER_CONFIRM=ai-platform-local")
        self.assertEqual(self.events, [])

    def test_refuses_a_confirmation_of_another_cluster(self):
        self.assert_intact(self.run_script(confirm="yes"), "AIP_DISASTER_CONFIRM=ai-platform-local")

    def test_refuses_other_profiles_and_clusters(self):
        cases = [({"PROFILE": "ci"}, "only the local profile"), ({"PROFILE": "local-lite"}, "only the local profile"),
                 ({"AIP_CLUSTER": "production"}, "must start with ai-platform"),
                 ({"AIP_CLUSTER": "ai-platform-ci"}, "not a local cluster"),
                 ({"AIP_DIR": str(self.root / ".local/openbao")}, "AIP_DIR"), ({"AIP_CACHE": "other"}, "AIP_CACHE")]
        for extra, message in cases:
            with self.subTest(extra=extra):
                self.assert_intact(self.run_script(confirm=extra.get("AIP_CLUSTER", "ai-platform-local"), **extra), message)

    def test_names_every_missing_part_before_deleting(self):
        (self.repo / "clusters/local/apps/backup.yaml").unlink()
        (self.repo / ".local/openbao/unseal.key").unlink()
        result = self.run_script()
        self.assert_intact(result, "no backup application: clusters/local/apps/backup.yaml")
        self.assertIn("unseal key", result.stderr)
        self.assertIn("preflight FAILED", self.report)
        self.assertIn("total", self.report)

    def test_refuses_data_it_cannot_restore(self):
        (self.repo / "clusters/local/apps/keycloak.yaml").write_text("kind: Application\n")
        self.assert_intact(self.run_script(), "keycloak")

    def test_refuses_an_unhealthy_or_incomplete_cluster(self):
        cases = [("FAKE_GIT_STATUS", " M clusters/local/root.yaml", "uncommitted"),
                 ("FAKE_DOCKER_STATUS", "1", "Docker"),
                 ("FAKE_CONTEXT", "admin@someone-else", "context"),
                 ("FAKE_CRONJOB", "", "CronJob backup/openbao-backup"),
                 ("FAKE_S3_SECRET", "", "Secret backup/backup-s3"),
                 ("FAKE_CNPG", "cluster.postgresql.cnpg.io/keycloak-db\n", "PostgreSQL"),
                 ("FAKE_MONGO", "statefulset.apps/librechat-mongodb\n", "MongoDB")]
        for name, value, message in cases:
            with self.subTest(name=name):
                self.assert_intact(self.run_script(**{name: value}), message)

    def test_refuses_an_unseal_key_the_cluster_does_not_use(self):
        for stored in (base64.b64encode(b"x" * 32).decode(), ""):
            with self.subTest(stored=stored):
                result = self.run_script(FAKE_UNSEAL_SECRET=stored)
                self.assert_intact(result, "differs from Secret openbao/openbao-unseal")
                self.assertNotIn(base64.b64encode(b"k" * 32).decode(), result.stdout + result.stderr + self.report)

    def test_refuses_an_unseal_key_the_deletion_or_up_sh_cannot_keep(self):
        inside = self.repo / ".local/ai-platform-local/keys"
        linked = self.repo / ".local/linked"
        outside = self.root / "keys"
        for folder in (inside, linked, outside):
            folder.mkdir()
        for folder in (inside, outside):
            (folder / "unseal.key").write_text("k" * 32)
        (linked / "unseal.key").symlink_to(inside / "unseal.key")
        for folder in (inside, linked, outside):
            with self.subTest(folder=folder):
                self.assert_intact(self.run_script(AIP_KEYS_DIR=str(folder)), "unseal key must stay in a .local directory")

    def test_refuses_a_symlinked_key_that_keys_sh_rejects(self):
        key = self.repo / ".local/openbao/unseal.key"
        (self.repo / ".local/safe").mkdir()
        key.rename(self.repo / ".local/safe/unseal.key")
        key.symlink_to("../safe/unseal.key")
        self.assert_intact(self.run_script(), "no 32-byte OpenBao unseal key")

    def test_refuses_when_neither_key_nor_secret_can_be_read(self):
        (self.bin / "base64").write_text("#!/bin/sh\nexit 1\n")
        (self.bin / "base64").chmod(0o755)
        self.assert_intact(self.run_script(FAKE_UNSEAL_SECRET=""), "differs from Secret openbao/openbao-unseal")

    def test_refuses_a_key_directory_reached_through_the_cluster_state(self):
        safe = self.repo / ".local/safe"
        safe.mkdir()
        (safe / "unseal.key").write_text("k" * 32)
        linked = self.repo / ".local/ai-platform-local/keys"
        linked.symlink_to(safe)
        self.assert_intact(self.run_script(AIP_KEYS_DIR=str(linked)), "unseal key must stay in a .local directory")

    def test_a_failed_copy_keeps_the_cluster(self):
        cases = [("FAKE_JOB_STATUS", "backup job"), ("FAKE_S3_EMPTY", "no copy in S3"), ("FAKE_CORRUPT", "checksum")]
        for name, message in cases:
            with self.subTest(name=name):
                self.assert_intact(self.run_script(**{name: "1"}), message)
                self.assertIn("FAILED", self.report)
                self.assertIn("total", self.report)

    def test_destroys_restores_and_reports(self):
        result = self.run_script()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        order = [e.split()[0] for e in self.events]
        self.assertEqual(order, ["backup", "down", "up", "restore-access", "restore", "openbao", "restore-access"])
        for step in STEPS:
            self.assertRegex(self.report, rf"(?m)^{step} ok \d+s$")
            self.assertIn(f"{step} ok", result.stdout)
        self.assertRegex(self.report, r"(?m)^total ok \d+s$")
        self.assertIn("US2.3", result.stdout)
        for value in ("old-admin", "old-db", "old-hr", "reader-secret", "token-openbao"):
            self.assertNotIn(value, result.stdout + result.stderr + self.report)
        self.assertEqual(list((self.repo / ".local/disaster").rglob("*.snap")), [])

    def test_shell_tracing_does_not_print_secrets(self):
        result = self.run_script(flags=("-x",))
        self.assertEqual(result.returncode, 0, result.stdout)
        key = base64.b64encode(b"k" * 32).decode()
        for value in (key, "old-admin", "old-db", "reader-secret", "token-openbao"):
            self.assertFalse(value in result.stdout + result.stderr, "a secret reached the trace")

    def test_a_failed_recreation_is_reported(self):
        result = self.run_script(FAKE_UP_STATUS="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertRegex(self.report, r"(?m)^delete ok \d+s$")
        self.assertRegex(self.report, r"(?m)^recreate FAILED \d+s$")
        self.assertRegex(self.report, r"(?m)^total FAILED \d+s$")

    def test_a_failed_restore_removes_the_temporary_access(self):
        result = self.run_script(FAKE_RESTORE_STATUS="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("restore-access removed", self.events)
        self.assertRegex(self.report, r"(?m)^restore FAILED \d+s$")

    def test_fails_when_the_restored_data_differs(self):
        result = self.run_script(FAKE_RESTORE_NOOP="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("differs", result.stderr)
        self.assertRegex(self.report, r"(?m)^compare FAILED \d+s$")

    def test_fails_when_the_copy_changed_in_s3_during_the_recreation(self):
        result = self.run_script(FAKE_CORRUPT_AFTER="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("checksum", result.stderr)
        self.assertNotIn("restore", self.events)

    def test_fails_when_services_do_not_come_back(self):
        result = self.run_script(FAKE_APPS_AFTER="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertRegex(self.report, r"(?m)^services FAILED \d+s$")

    def test_never_purges_or_removes_volumes(self):
        text = SCRIPT.read_text()
        self.assertNotIn("purge.sh", text)
        self.assertNotIn("docker volume", text)
        self.assertNotIn("docker rm", text)


if __name__ == "__main__":
    unittest.main()
