#!/usr/bin/env python3
"""Checks the log collector and the access log storage (004 T006, T010); needs helm and Docker, no cluster."""

import json
import pathlib
import re
import shutil
import subprocess
import tempfile
import unittest

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
CHART = ROOT / "platform" / "monitoring" / "access-log"
NAMESPACE = "log-collector"
FIELDS = [
    "start_time", "stream_id", "route", "upstream_cluster", "response_code",
    "response_flags", "duration_ms", "bytes_received", "bytes_sent",
]
PHRASE = "CONTROL-PHRASE-7f3a"
UPLOAD = ("--set", "s3.enabled=true", "--set", "s3.endpoint=http://s3.invalid:8333", "--set", "s3.bucket=access-log")
GATEWAY_PODS = "/var/log/pods/envoy-gateway-system_envoy-envoy-gateway-system-models-*/envoy/*.log"


def load(path):
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def run(*command, **kwargs):
    return subprocess.run(command, capture_output=True, encoding="utf-8", check=False, **kwargs)


def render(*arguments):
    result = run("helm", "template", "log-collector", str(CHART), "--namespace", NAMESPACE, *arguments)
    assert result.returncode == 0, result.stderr
    return [d for d in yaml.safe_load_all(result.stdout) if d]


def one(documents, kind):
    found = [d for d in documents if d["kind"] == kind]
    assert len(found) == 1, f"expected one {kind}, got {len(found)}"
    return found[0]


class Config(unittest.TestCase):
    def setUp(self):
        self.base = load(CHART / "files" / "vector.yaml")
        self.s3 = yaml.safe_load(one(render(*UPLOAD), "ConfigMap")["data"]["s3.yaml"])

    def test_reads_only_allowed_pod_files_without_the_api(self):
        sources = self.base["sources"]
        self.assertEqual({s["type"] for s in sources.values()}, {"file"})
        self.assertEqual(sources["gateway_proxy"]["include"], [GATEWAY_PODS])
        allowed = re.compile(r"^/var/log/pods/(argocd|cert-manager|external-secrets|keda|kyverno)_\*/\*/\*\.log$"
                             r"|^/var/log/pods/envoy-gateway-system_\*/(envoy-gateway|ai-gateway-controller)/\*\.log$")
        for path in sources["platform"]["include"]:
            self.assertRegex(path, allowed)

    def test_the_access_log_keeps_the_fields_of_the_gateway_format(self):
        gateway = (ROOT / "apps" / "gateway" / "chart" / "templates" / "gateway.yaml").read_text(encoding="utf-8")
        block = gateway[gateway.index("type: JSON"):gateway.index("sinks:")]
        self.assertEqual(re.findall(r'^ {14}(\w+): "', block, re.M), FIELDS)

    def test_s3_only_uploads_and_never_drops(self):
        sink = self.s3["sinks"]["access_s3"]
        self.assertEqual(sink["inputs"], ["access_log"])
        self.assertEqual(sink["healthcheck"], {"enabled": False})
        self.assertEqual((sink["buffer"]["type"], sink["buffer"]["when_full"]), ("disk", "block"))
        self.assertTrue(sink["key_prefix"].startswith("access-log/"))

    def test_loki_can_never_stall_the_upload(self):
        sinks = [s for s in self.base["sinks"].values() if s["type"] == "loki"]
        self.assertEqual(len(sinks), 2)
        for sink in sinks:
            self.assertEqual(sink["buffer"]["when_full"], "drop_newest")
            self.assertEqual(sink["endpoint"], "http://loki.monitoring.svc:3100")


@unittest.skipUnless(shutil.which("docker"), "Docker is required to run Vector")
class Vector(unittest.TestCase):
    """Runs the pinned image: feeds pod log lines in and reads what would leave the node."""

    def test_config_is_valid_and_texts_do_not_pass(self):
        image = load(CHART / "values.yaml")["image"]
        access = json.dumps({**{f: f"v-{f}" for f in FIELDS}, "response_code": 200, "prompt": PHRASE})
        cri = "2027-01-02T10:00:00.000000000Z {} {} {}"
        models = "envoy-gateway-system_envoy-envoy-gateway-system-models-1a2b-x_uid"
        files = {
            f"{models}/envoy/0.log": [
                cri.format("stdout", "F", access),
                cri.format("stdout", "F", f"plain text {PHRASE}"),
                cri.format("stdout", "F", json.dumps({"message": PHRASE})),
                cri.format("stdout", "P", f'{{"start_time": "{PHRASE}'),
                cri.format("stderr", "F", access),
                cri.format("stdout", "F", json.dumps({**{f: 1 for f in FIELDS}, "route": {"nested": PHRASE}})),
            ],
            f"{models}/ai-gateway-extproc/0.log": [cri.format("stderr", "F", PHRASE)],
            "librechat_librechat-x_uid/librechat/0.log": [cri.format("stdout", "F", PHRASE)],
            "postgres_keycloak-db-1_uid/postgres/0.log": [cri.format("stdout", "F", PHRASE)],
            "keda_keda-operator-x_uid/keda-operator/0.log": [cri.format("stderr", "F", "operator started")],
        }
        with tempfile.TemporaryDirectory() as work:
            work = pathlib.Path(work)
            work.chmod(0o755)
            for name, lines in files.items():
                path = work / "pods" / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("".join(line + "\n" for line in lines), encoding="utf-8")
            (work / "config").mkdir()
            shipped = one(render(*UPLOAD), "ConfigMap")["data"]
            for name, text in shipped.items():
                # Vector leaves ${...} as it is unless a dangerous flag is set
                self.assertNotIn("${", text)
                (work / "config" / name).write_text(text, encoding="utf-8")
            # the sinks under test are replaced by the console, everything before them is the shipped config
            config = load(work / "config" / "vector.yaml")
            config["sinks"] = {
                name: {"type": "console", "inputs": sink["inputs"], "encoding": {"codec": "json"}}
                for name, sink in config["sinks"].items()
            }
            (work / "console.yaml").write_text(yaml.safe_dump(config), encoding="utf-8")

            base = ["docker", "run", "--rm", "--network", "none", "--read-only", "--tmpfs", "/var/lib/vector"]
            valid = run(*base, "-v", f"{work}/config:/etc/vector:ro", image, "validate",
                        "--no-environment", "/etc/vector/vector.yaml", "/etc/vector/s3.yaml")
            self.assertEqual(valid.returncode, 0, valid.stdout + valid.stderr)

            output = self.collect(base, f"aip-vector-test-{work.name}", work, image)
        events = [json.loads(line) for line in output.splitlines() if line.startswith("{")]
        self.assertNotIn(PHRASE, json.dumps(events))
        records = [e for e in events if "stream_id" in e]
        self.assertEqual(len(records), 2, events)
        self.assertEqual([sorted(r) for r in records], [sorted(FIELDS)] * 2)
        # a nested value in an allowed field is emptied
        self.assertIsNone(records[1]["route"])
        platform = [e for e in events if "namespace" in e]
        self.assertEqual([(e["namespace"], e["container"], e["message"]) for e in platform],
                         [("keda", "keda-operator", "operator started")])

    def collect(self, base, name, work, image):
        """Starts Vector, waits for it to read the files and stops only this container."""
        started = run(*base[:2], "-d", *base[3:], "--name", name, "-v", f"{work}/console.yaml:/etc/vector/console.yaml:ro",
                      "-v", f"{work}/pods:/var/log/pods:ro", image, "--config", "/etc/vector/console.yaml")
        self.assertEqual(started.returncode, 0, started.stderr)
        try:
            run("sleep", "8")
            logs = run("docker", "logs", name)
        finally:
            run("docker", "rm", "-f", name)
        return logs.stdout


class Chart(unittest.TestCase):
    def test_pod_has_no_token_and_no_more_of_the_node_than_the_logs(self):
        documents = render()
        self.assertEqual(sorted(d["kind"] for d in documents),
                         ["ConfigMap", "DaemonSet", "Namespace", "NetworkPolicy", "ServiceAccount"])
        pod = one(documents, "DaemonSet")["spec"]["template"]["spec"]
        self.assertFalse(pod["automountServiceAccountToken"])
        self.assertFalse(one(documents, "ServiceAccount")["automountServiceAccountToken"])
        (container,) = pod["containers"]
        security = container["securityContext"]
        self.assertTrue(security["readOnlyRootFilesystem"])
        self.assertFalse(security["allowPrivilegeEscalation"])
        self.assertEqual(security["capabilities"], {"drop": ["ALL"]})
        self.assertRegex(container["image"], r"^docker\.io/timberio/vector:0\.64\.0-distroless-libc@sha256:[0-9a-f]{64}$")
        self.assertIn("limits", container["resources"])
        paths = {v["hostPath"]["path"]: v["name"] for v in pod["volumes"] if "hostPath" in v}
        self.assertEqual(sorted(paths), ["/var/lib/log-collector", "/var/log/pods"])
        mounts = {m["name"]: m for m in container["volumeMounts"]}
        self.assertTrue(mounts[paths["/var/log/pods"]]["readOnly"])

    def test_without_storage_settings_nothing_goes_to_s3(self):
        documents = render()
        self.assertNotIn("secretKeyRef", json.dumps(documents))
        self.assertNotIn("s3.yaml", one(documents, "ConfigMap")["data"])
        egress = one(documents, "NetworkPolicy")["spec"]["egress"]
        self.assertEqual(sorted(p["port"] for r in egress for p in r["ports"]), [53, 53, 3100])

    def test_storage_is_reached_only_at_the_given_address(self):
        documents = render(*UPLOAD, "--set-json", 's3.cidrs=["10.5.0.232/32"]', "--set", "s3.port=8333")
        egress = one(documents, "NetworkPolicy")["spec"]["egress"]
        self.assertIn({"to": [{"ipBlock": {"cidr": "10.5.0.232/32"}}], "ports": [{"protocol": "TCP", "port": 8333}]}, egress)
        self.assertIn("s3.yaml", one(documents, "ConfigMap")["data"])
        env = one(documents, "DaemonSet")["spec"]["template"]["spec"]["containers"][0]["env"]
        keys = {e["valueFrom"]["secretKeyRef"]["key"] for e in env if "valueFrom" in e}
        self.assertEqual(keys, {"access-key-id", "secret-access-key"})
        names = {e["valueFrom"]["secretKeyRef"]["name"] for e in env if "valueFrom" in e}
        self.assertEqual(names, {"access-log-s3"})

    def test_loki_accepts_the_collector(self):
        policy = load(ROOT / "platform" / "monitoring" / "loki" / "network-policy.yaml")
        peers = [p for r in policy["spec"]["ingress"] for p in r["from"] if "namespaceSelector" in p]
        self.assertEqual(peers, [{
            "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": NAMESPACE}},
            "podSelector": {"matchLabels": {"app.kubernetes.io/name": "log-collector"}},
        }])

    def test_pod_policies_pass_only_with_the_exception(self):
        template = one(render(), "DaemonSet")["spec"]["template"]
        metadata = {**template["metadata"], "name": "log-collector-x", "namespace": NAMESPACE}
        pod = {"apiVersion": "v1", "kind": "Pod", "metadata": metadata, "spec": template["spec"]}
        policies = [str(p) for p in sorted((ROOT / "policies" / "pods").glob("*.yaml"))]
        with tempfile.TemporaryDirectory() as work:
            path = pathlib.Path(work) / "pod.yaml"
            path.write_text(yaml.safe_dump(pod), encoding="utf-8")
            command = ["kyverno", "apply", *policies, "--resource", str(path)]
            denied = run(*command)
            self.assertRegex(denied.stdout, r"pass: 1, fail: 2, warn: 0, error: 0")
            for profile in ("local", "ci", "prod"):
                allowed = run(*command, "--exception", str(ROOT / "clusters" / profile / "policies.yaml"))
                self.assertRegex(allowed.stdout, r"pass: 1, fail: 0, warn: 0, error: 0, skip: 2", allowed.stderr)
            pod["spec"]["volumes"].append({"name": "x", "hostPath": {"path": "/var/lib"}})
            path.write_text(yaml.safe_dump(pod), encoding="utf-8")
            wider = run(*command, "--exception", str(ROOT / "clusters" / "local" / "policies.yaml"))
            self.assertRegex(wider.stdout, r"fail: [1-9]")

    def test_local_and_ci_run_it_with_the_upload_off(self):
        for profile in ("local", "local-lite", "ci"):
            app = load(ROOT / "clusters" / profile / "apps" / "log-collector.yaml")
            self.assertEqual(app["spec"]["source"]["path"], "platform/monitoring/access-log")
            self.assertEqual(app["spec"]["destination"]["namespace"], NAMESPACE)
            self.assertNotIn("helm", app["spec"]["source"])
        self.assertFalse(load(CHART / "values.yaml")["s3"]["enabled"])


class Storage(unittest.TestCase):
    """The functions of s3.sh are run on a copy of the repository; no container is started."""

    def s3_config(self, existing=None):
        with tempfile.TemporaryDirectory() as work:
            work = pathlib.Path(work)
            for directory in ("scripts/local", "infra/modules/storage"):
                shutil.copytree(ROOT / directory, work / directory)
            script = work / "scripts" / "local" / "s3.sh"
            text = script.read_text(encoding="utf-8")
            script.write_text(text[:text.index("case ${1:-} in")], encoding="utf-8")
            directory = work / "state"
            directory.mkdir()
            if existing:
                (directory / "keys.env").write_text(existing, encoding="utf-8")
            result = run("bash", "-c", 'source "$1"; dir=$2; read_retention; keys; keys; configuration; '
                         'lifecycle; echo; log_lifecycle', "bash", str(script), str(directory))
            self.assertEqual(result.returncode, 0, result.stderr)
            backups, logs = result.stdout.splitlines()
            return json.loads((directory / "s3.json").read_text()), (directory / "keys.env").read_text(), backups, logs

    def test_the_log_writer_has_its_own_bucket_and_only_uploads(self):
        config, _, backups, logs = self.s3_config()
        identities = {i["name"]: i for i in config["identities"]}
        self.assertEqual(identities["logger"]["actions"], [])
        self.assertEqual(identities["logger"]["policyNames"], ["append"])
        policies = {p["name"]: json.loads(p["content"])["Statement"] for p in config["policies"]}
        self.assertEqual(policies["append"], [{"Effect": "Allow", "Action": ["s3:PutObject"],
                                               "Resource": ["arn:aws:s3:::access-log/access-log/*"]}])
        self.assertNotIn("access-log", json.dumps(policies["upload"]))
        self.assertNotIn("access-log", backups)
        self.assertIn("<Prefix>access-log/</Prefix></Filter><Expiration><Days>365</Days>", logs)
        self.assertIn("<NoncurrentDays>365</NoncurrentDays>", logs)

    def test_existing_keys_are_kept_and_the_new_one_is_added(self):
        old = "".join(f"{r}_KEY=k{r}\n{r}_SECRET=s{r}\n" for r in ("ADMIN", "WRITER", "READER"))
        config, keys, _, _ = self.s3_config(old)
        self.assertTrue(keys.startswith(old))
        self.assertEqual(keys.count("LOGGER_KEY="), 1)
        self.assertEqual(keys.count("ADMIN_KEY="), 1)


if __name__ == "__main__":
    unittest.main()
