#!/usr/bin/env python3
"""OpenBao raft snapshot backups (004 T021): offline render, policies and script behaviour."""

import json
import os
import pathlib
import subprocess
import tempfile
import unittest

import yaml

REPO = pathlib.Path(__file__).resolve().parents[2]
CHART = REPO / "platform" / "data" / "backup"
POLICIES = [
    "policies/images/public-images.yaml",
    "policies/pods/disallow-privileges.yaml",
    "policies/pods/require-limits.yaml",
    "policies/pods/require-non-root.yaml",
    "policies/secrets/secrets-in-env.yaml",
]
LOCAL = ("--values", str(CHART / "values-local.yaml"))


def render(*args):
    result = subprocess.run(
        ["helm", "template", "backup", str(CHART), "--namespace", "backup", *args],
        capture_output=True, encoding="utf-8", check=False,
    )
    if result.returncode:
        raise AssertionError(result.stderr)
    return [doc for doc in yaml.safe_load_all(result.stdout) if doc]


def only(docs, kind):
    (doc,) = [d for d in docs if d["kind"] == kind]
    return doc


def pod(docs):
    return only(docs, "CronJob")["spec"]["jobTemplate"]["spec"]["template"]


def environment(container):
    return {e["name"]: e.get("value") for e in container["env"]}


class RenderTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.docs = render()
        cls.spec = pod(cls.docs)["spec"]

    def test_six_hour_snapshot_under_its_own_prefix(self):
        job = only(self.docs, "CronJob")
        self.assertEqual(job["metadata"]["name"], "openbao-backup")
        self.assertEqual(job["spec"]["schedule"], "15 */6 * * *")
        self.assertEqual(job["spec"]["concurrencyPolicy"], "Forbid")
        (upload,) = self.spec["containers"]
        self.assertEqual(environment(upload)["PREFIX"], "openbao")

    def test_login_uses_a_short_token_for_openbao_only(self):
        account = only(self.docs, "ServiceAccount")
        self.assertEqual(account["metadata"]["name"], "openbao-backup")
        self.assertEqual(self.spec["serviceAccountName"], "openbao-backup")
        self.assertIs(account["automountServiceAccountToken"], False)
        self.assertIs(self.spec["automountServiceAccountToken"], False)
        (projected,) = [v for v in self.spec["volumes"] if "projected" in v]
        token = projected["projected"]["sources"][0]["serviceAccountToken"]
        self.assertEqual((token["audience"], token["expirationSeconds"]), ("openbao", 600))
        (upload,) = self.spec["containers"]
        self.assertNotIn("token", [m["name"] for m in upload["volumeMounts"]])

    def test_never_holds_the_unseal_key(self):
        self.assertNotIn("unseal", yaml.safe_dump(self.docs))

    def test_tls_by_default_and_plain_http_only_in_local(self):
        (snapshot,) = self.spec["initContainers"]
        self.assertEqual(environment(snapshot)["BAO_ADDR"], "https://openbao.openbao.svc:8200")
        self.assertEqual(environment(snapshot)["BAO_CACERT"], "/ca/ca.crt")
        (ca,) = [v for v in self.spec["volumes"] if v["name"] == "ca"]
        self.assertEqual([i["key"] for i in ca["secret"]["items"]], ["ca.crt"])
        local = pod(render(*LOCAL))["spec"]
        self.assertEqual(environment(local["initContainers"][0])["BAO_ADDR"], "http://openbao.openbao.svc:8200")
        self.assertNotIn("ca", [v["name"] for v in local["volumes"]])

    def test_pods_are_unprivileged_and_pinned(self):
        self.assertIs(self.spec["securityContext"]["runAsNonRoot"], True)
        for container in self.spec["initContainers"] + self.spec["containers"]:
            self.assertRegex(container["image"], r"@sha256:[0-9a-f]{64}$")
            self.assertIs(container["securityContext"]["readOnlyRootFilesystem"], True)
            self.assertEqual(container["securityContext"]["capabilities"], {"drop": ["ALL"]})
        self.assertFalse([d for d in self.docs if d["kind"] == "Secret"])

    def test_snapshot_image_matches_the_server(self):
        server = yaml.safe_load((REPO / "platform/security/openbao/values.yaml").read_text(encoding="utf-8"))
        tag = server["openbao"]["server"]["image"]["tag"]
        self.assertEqual(self.spec["initContainers"][0]["image"], f"quay.io/openbao/openbao:{tag}")

    def test_network_allows_only_dns_openbao_and_given_storage(self):
        policy = only(self.docs, "NetworkPolicy")["spec"]
        self.assertEqual(policy["policyTypes"], ["Ingress", "Egress"])
        self.assertEqual(policy["ingress"], [])
        self.assertEqual([sorted({p["port"] for p in r["ports"]}) for r in policy["egress"]], [[53], [8200]])
        self.assertLessEqual(policy["podSelector"]["matchLabels"].items(), pod(self.docs)["metadata"]["labels"].items())
        docs = render("--set-json", 's3.cidrs=["192.0.2.10/32"]', "--set", "s3.port=8333")
        rules = [r for d in docs if d["kind"] == "NetworkPolicy" for r in d["spec"]["egress"]]
        self.assertEqual(rules[-1], {"to": [{"ipBlock": {"cidr": "192.0.2.10/32"}}],
                                     "ports": [{"protocol": "TCP", "port": 8333}]})

    def test_cluster_policies_accept_the_pod(self):
        resource = {"apiVersion": "v1", "kind": "Pod", "metadata": {"name": "openbao-backup", "namespace": "backup"},
                    "spec": self.spec}
        with tempfile.TemporaryDirectory() as directory:
            path = pathlib.Path(directory) / "pod.yaml"
            path.write_text(yaml.safe_dump(resource), encoding="utf-8")
            result = subprocess.run(
                ["kyverno", "apply", *(str(REPO / p) for p in POLICIES), "--resource", str(path)],
                capture_output=True, encoding="utf-8", check=False,
            )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(f"pass: {len(POLICIES)}, fail: 0", result.stdout)


class OpenBaoSideTest(unittest.TestCase):
    """What platform/security/openbao must grant so that the job can work."""

    @classmethod
    def setUpClass(cls):
        chart = REPO / "platform" / "security" / "openbao"
        values = yaml.safe_load((chart / "values.yaml").read_text(encoding="utf-8"))
        cls.bootstrap = values["bootstrap"]["config"]
        cls.network = yaml.safe_load((chart / "network-policy.yaml").read_text(encoding="utf-8"))
        cls.docs = render()

    def block(self, start):
        """Returns one request of the self-init configuration up to the next one."""
        self.assertIn(start, self.bootstrap)
        return self.bootstrap.split(start, 1)[1].split('request "', 1)[0]

    def test_policy_allows_only_reading_a_snapshot(self):
        policy = self.block('path = "sys/policies/acl/openbao-backup"').split("<<EOT", 1)[1].split("EOT", 1)[0]
        self.assertEqual(
            [line.strip() for line in policy.splitlines() if line.strip()],
            ['path "sys/storage/raft/snapshot" {', 'capabilities = ["read"]', "}"],
        )

    def test_auth_role_is_bound_to_the_job_identity(self):
        (snapshot,) = pod(self.docs)["spec"]["initContainers"]
        role = environment(snapshot)["ROLE"]
        account = only(self.docs, "ServiceAccount")["metadata"]["name"]
        request = self.block(f'path = "auth/kubernetes/role/{role}"')
        for line in (
            f'bound_service_account_names = ["{account}"]',
            'bound_service_account_namespaces = ["backup"]',
            'audience = "openbao"',
            'token_policies = ["openbao-backup"]',
            'token_ttl = "10m"',
            'token_max_ttl = "10m"',
        ):
            self.assertIn(line, request)

    def test_server_accepts_the_backup_pods(self):
        peer = {
            "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "backup"}},
            "podSelector": {"matchLabels": {"app.kubernetes.io/name": "openbao-backup"}},
        }
        rules = [r for r in self.network["spec"]["ingress"] if peer in r["from"]]
        self.assertEqual(rules, [{"from": [peer], "ports": [{"protocol": "TCP", "port": 8200}]}])
        self.assertLessEqual(peer["podSelector"]["matchLabels"].items(), pod(self.docs)["metadata"]["labels"].items())

    def test_renovate_updates_both_openbao_pins_together(self):
        config = json.loads((REPO / "renovate.json").read_text(encoding="utf-8"))
        rules = [r for r in config["packageRules"] if r.get("matchDepNames") == ["quay.io/openbao/openbao"]]
        self.assertEqual([r.get("groupName") for r in rules], ["openbao"])


class ScriptTest(unittest.TestCase):
    """Runs the rendered shell with fake tools."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.work = pathlib.Path(directory.name)
        (self.work / "out").mkdir()
        self.spec = pod(render())["spec"]

    def run_script(self, container, tool, body):
        path = self.work / tool
        path.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
        path.chmod(0o755)
        script = container["command"][-1].replace("/work", str(self.work / "out"))
        env = {"PATH": f"{self.work}:{os.environ['PATH']}", "PREFIX": "openbao", "BUCKET": "example", "ROLE": "openbao-backup"}
        return subprocess.run(["sh", "-c", script], env=env, capture_output=True, encoding="utf-8", check=False)

    def test_snapshot_is_stored_with_its_checksum(self):
        fake = 'case "$1" in write) echo t;; *) for last; do :; done; test "$BAO_TOKEN" = t && echo data > "$last";; esac'
        result = self.run_script(self.spec["initContainers"][0], "bao", fake)
        self.assertEqual(result.returncode, 0, result.stderr)
        (file,) = (self.work / "out").glob("*.snap")
        check = subprocess.run(["sha256sum", "-c", f"{file.name}.sha256"], cwd=file.parent, capture_output=True)
        self.assertEqual(check.returncode, 0)

    def test_failed_login_or_snapshot_fails_the_pod(self):
        for fake in ("exit 2", 'case "$1" in write) echo t;; *) exit 2;; esac'):
            with self.subTest(fake=fake):
                result = self.run_script(self.spec["initContainers"][0], "bao", fake)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(list((self.work / "out").glob("*.sha256")), [])

    def test_upload_never_reads_lists_or_deletes(self):
        result = self.run_script(self.spec["containers"][0], "rclone", 'echo "$@"')
        self.assertEqual(result.returncode, 0, result.stderr)
        args = result.stdout.split()
        self.assertEqual(args[:1], ["copy"])
        self.assertIn(":s3:example/openbao", args)
        for flag in ("--no-check-dest", "--no-traverse", "--s3-no-check-bucket", "--s3-no-head", "--s3-no-head-object"):
            self.assertIn(flag, args)


if __name__ == "__main__":
    unittest.main()
