"""Checks that docs/runbooks/disaster-recovery.md names only what exists in the repository (009 T008)."""

import os
import pathlib
import re
import subprocess
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
RUNBOOK = ROOT / "docs/runbooks/disaster-recovery.md"
TOP = "apps|clusters|docs|infra|observability|platform|policies|scripts|serving|talos|tests"


# Stand-ins that run the runbook blocks without a cluster; every call is logged.
STUBS = {
    "kubectl": """echo "kubectl $*" >>"$LOG"
case "$*" in *"delete pod"*) exit "${POD_DELETE_STATUS:-0}" ;; esac
for arg; do [ "$arg" = token ] && { echo test-jwt; exit 0; }; [ "$arg" = -- ] && break; done
while [ $# -gt 0 ]; do [ "$1" = -- ] && { shift; exec "$@"; }; shift; done
""",
    "bao": """echo "bao $*" >>"$LOG"
case "$*" in
  "write -field=token"*) cat >/dev/null; echo test-token ;;
  "operator raft snapshot restore"*) cat >/dev/null; exit "${RESTORE_STATUS:-0}" ;;
  "delete auth/kubernetes/role/"*) exit "${ROLE_DELETE_STATUS:-0}" ;;
  "policy write"*) cat >/dev/null ;;
  "list auth/kubernetes/role") exit "${ROLE_LIST_STATUS:-0}" ;;
esac
""",
    "mongorestore": """echo "mongorestore $*" >>"$LOG"
for arg; do case "$arg" in --config=*) config=${arg#--config=} ;; esac; done
[ -f "$config" ] && echo "config is a file on disk" >>"$LOG"
cat "$config" >"$SEEN"
exit "${RESTORE_STATUS:-0}"
""",
}


def read(path):
    return (ROOT / path).read_text(encoding="utf-8")


class DisasterRunbookTest(unittest.TestCase):
    def setUp(self):
        self.assertTrue(RUNBOOK.is_file(), "docs/runbooks/disaster-recovery.md is missing")
        self.text = RUNBOOK.read_text(encoding="utf-8")

    def section(self, title):
        match = re.search(rf"(?ms)^## {re.escape(title)}$(.*?)(?=^## |\Z)", self.text)
        self.assertIsNotNone(match, f"no section '{title}'")
        return match.group(1)

    def test_has_both_procedures_and_their_limits(self):
        for title in ("Before you start", "Recover in the same location", "Relocate to another location",
                      "Verify", "Not verified"):
            self.assertTrue(self.section(title).strip(), title)

    def test_links_and_paths_exist(self):
        links = re.findall(r"\]\((?!https?:|#)([^)#]+)", self.text)
        self.assertTrue(links)
        for link in links:
            self.assertTrue((RUNBOOK.parent / link).exists(), link)
        for path in re.findall(rf"(?<![\w./-])(?:\./)?((?:{TOP})/[\w./-]*[\w/])", re.sub(r"\]\([^)]*\)", "]", self.text)):
            self.assertTrue((ROOT / path).exists(), path)

    def test_make_targets_exist(self):
        for target in re.findall(r"\bmake ([a-z][a-z0-9-]*)", self.text):
            self.assertRegex(read("Makefile"), rf"(?m)^{target}:")

    def test_relocation_variables_exist(self):
        names = re.findall(r"(?m)^\| `([a-z_]+)` \|", self.section("Relocate to another location"))
        self.assertGreaterEqual(set(names), {"name", "region", "backup_region", "gpu_platform", "gpu_preset"})
        declared = re.findall(r'(?m)^variable "(\w+)"', read("infra/envs/prod/cluster/variables.tf"))
        self.assertLessEqual(set(names), set(declared))

    def test_h200_card_memory_matches_the_catalog(self):
        value = re.search(r"gpu-h200-sxm:\s*\n\s*cardMemoryGiB: (\d+)", read("serving/catalog/gpu-types.yaml")).group(1)
        self.assertIn(f"cardMemoryGiB: {value}", self.section("Relocate to another location"))

    def test_failed_openbao_restore_removes_the_temporary_access(self):
        section = self.section("Recover in the same location")
        self.assertIn("bao delete auth/kubernetes/role/openbao-restore", section)
        self.assertIn("bao policy delete openbao-restore", section)

    def run_block(self, script, **env):
        with tempfile.TemporaryDirectory() as tmp:
            work = pathlib.Path(tmp)
            for name, body in STUBS.items():
                (work / name).write_text(f"#!/bin/sh\n{body}", encoding="utf-8")
                (work / name).chmod(0o700)
            (work / "path/to").mkdir(parents=True)
            for name in ("copy.snap", "copy.archive.gz"):
                (work / "path/to" / name).write_bytes(b"data")
            env = {**os.environ, "PATH": f"{tmp}:{os.environ['PATH']}", "LOG": f"{tmp}/log", "SEEN": f"{tmp}/seen", **env}
            done = subprocess.run(["bash", "-c", script], cwd=tmp, env=env, capture_output=True, text=True, timeout=30)
            seen = (work / "seen").read_text(encoding="utf-8") if (work / "seen").exists() else ""
            return done.returncode, (work / "log").read_text(encoding="utf-8"), seen

    def blocks(self, title):
        match = re.search(rf"(?ms)^### {re.escape(title)}$(.*?)(?=^##|\Z)", self.text)
        self.assertIsNotNone(match, f"no section '{title}'")
        return re.findall(r"(?ms)^```bash\n(.*?)^```", match.group(1))

    def test_openbao_pod_is_deleted_only_after_a_successful_restore(self):
        script = self.blocks("Restore the OpenBao snapshot")[0]
        _, log, _ = self.run_block(script)
        self.assertIn("delete pod openbao-0", log)
        status, log, _ = self.run_block(script, RESTORE_STATUS="1")
        self.assertNotEqual(status, 0, "a failed restore must not look successful")
        self.assertNotIn("delete pod openbao-0", log)
        self.assertIn("bao delete auth/kubernetes/role/openbao-restore", log)
        self.assertIn("bao policy delete openbao-restore", log)
        self.assertNotIn("test-token", log)

    def test_openbao_pod_that_was_not_deleted_is_not_reported_as_success(self):
        script = self.blocks("Restore the OpenBao snapshot")[0]
        status, _, _ = self.run_block(script, POD_DELETE_STATUS="1")
        self.assertNotEqual(status, 0)

    def test_openbao_removal_reports_a_partial_failure_and_lists_what_is_left(self):
        script = "\n".join(self.blocks("Restore the OpenBao snapshot")) + "\nremove_restore_access\n"
        status, log, _ = self.run_block(script, ROLE_DELETE_STATUS="1")
        self.assertNotEqual(status, 0)
        self.assertIn("bao policy delete openbao-restore", log)
        self.assertIn("bao list auth/kubernetes/role", log)
        self.assertIn("bao policy list", log)
        # the administrator role always exists, so a failed role list leaves the removal unverified
        status, _, _ = self.run_block(script, ROLE_LIST_STATUS="2")
        self.assertNotEqual(status, 0)
        status, _, _ = self.run_block(script)
        self.assertEqual(status, 0)

    def test_openbao_removal_in_a_new_shell_targets_the_same_cluster(self):
        section = self.section("Recover in the same location")
        self.assertRegex(section, r"new shell after [^.\n]*`export KUBECONFIG")

    def test_mongodb_password_is_never_written_to_disk_or_arguments(self):
        script = self.blocks("Restore the MongoDB dump")[0]
        password = 'pa ss$rd'
        for restore_status in ("0", "3"):
            status, log, seen = self.run_block(script, RESTORE_STATUS=restore_status,
                                               MONGO_INITDB_ROOT_USERNAME="root", MONGO_INITDB_ROOT_PASSWORD=password)
            self.assertEqual(status, int(restore_status))
            self.assertNotIn(password, log)
            self.assertNotIn("config is a file on disk", log)
            self.assertEqual(seen, f'password: "{password}"\n')

    def test_downloaded_copies_are_private_and_removed(self):
        section = self.section("Before you start")
        self.assertIn("umask 077", section)
        self.assertRegex(section, r"(?i)delete (them|the downloaded copies)[^.]*stop the recovery")

    def test_every_database_with_dumps_has_a_restore_step(self):
        # US2.3: chat history is in MongoDB, so its copies must be listed and restored
        self.assertTrue((ROOT / "platform/data/backup/templates/mongodb.yaml").is_file())
        self.assertIn("`6h/mongodb/`", self.section("What is recovered"))
        self.assertIn("mongorestore", self.section("Recover in the same location"))

    def test_the_defined_database_clusters_are_named(self):
        name = re.search(r"(?m)^database:\n(?:  .*\n)*?  name: ([\w-]+)", read("platform/security/keycloak/values.yaml")).group(1)
        self.assertIn(f"`{name}`", self.section("Recover in the same location"))
        self.assertNotIn("No database `Cluster` is defined", self.text)

    def test_backup_prefixes_match_retention(self):
        prefixes = re.findall(r'(?m)^\s+"([a-z0-9]+/)"\s+= \d+', read("infra/modules/storage/retention.tf"))
        self.assertTrue(prefixes)
        for prefix in prefixes:
            self.assertIn(f"`{prefix}", self.text)


if __name__ == "__main__":
    unittest.main()
