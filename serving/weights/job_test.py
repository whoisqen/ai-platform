#!/usr/bin/env python3
"""Renders the weights job chart and checks the Job, ConfigMap and network rules."""

import base64
import copy
import hashlib
import pathlib
import subprocess
import tempfile
import unittest

import yaml

CHART = pathlib.Path(__file__).resolve().parent
SUMS = f"{'a' * 64}  config.json\n{'b' * 64}  model.safetensors\n"
RECORD = {
    "name": "example-chat",
    "engine": "vllm",
    "revision": "0" * 39 + "1",
    "sha256": hashlib.sha256(SUMS.encode()).hexdigest(),
    "sourceRepo": "example-org/Example-Chat-1B",
}


def helm(*overrides, sums=SUMS):
    with tempfile.TemporaryDirectory() as directory:
        listing = pathlib.Path(directory) / "SHA256SUMS"
        listing.write_text(sums, encoding="utf-8")
        args = ["helm", "template", "release", str(CHART), "--set-file", f"sums={listing}"]
        for number, values in enumerate((RECORD, *overrides)):
            path = pathlib.Path(directory) / f"{number}.yaml"
            path.write_text(yaml.safe_dump(values), encoding="utf-8")
            args += ["-f", str(path)]
        return subprocess.run(args, capture_output=True, text=True)


def render(*overrides, sums=SUMS):
    result = helm(*overrides, sums=sums)
    if result.returncode:
        raise AssertionError(result.stderr)
    return {o["kind"]: o for o in yaml.safe_load_all(result.stdout) if o}


class JobTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.objects = render()
        cls.pod = cls.objects["Job"]["spec"]["template"]["spec"]
        (cls.container,) = cls.pod["containers"]

    def test_listing_is_passed_byte_for_byte(self):
        encoded = self.objects["ConfigMap"]["binaryData"]["SHA256SUMS"]
        self.assertEqual(base64.b64decode(encoded), SUMS.encode())

    def test_script_is_the_tested_one(self):
        script = (CHART / "fetch.sh").read_text(encoding="utf-8")
        self.assertEqual(self.objects["ConfigMap"]["data"]["fetch.sh"].strip(), script.strip())

    def test_environment_points_at_the_pinned_revision_over_https(self):
        env = {e["name"]: e["value"] for e in self.container["env"]}
        self.assertEqual(
            env["SOURCE_URL"],
            f"https://huggingface.co/example-org/Example-Chat-1B/resolve/{RECORD['revision']}",
        )
        self.assertEqual(env["TARGET_DIR"], f"/weights/example-chat/{RECORD['revision']}")
        self.assertEqual(env["SUMS_SHA256"], RECORD["sha256"])
        self.assertNotIn("CURL_PROTO", env)

    def test_pod_is_restricted(self):
        self.assertIs(self.pod["automountServiceAccountToken"], False)
        self.assertIs(self.pod["securityContext"]["runAsNonRoot"], True)
        self.assertEqual(self.pod["securityContext"]["runAsUser"], 65534)
        self.assertEqual(self.pod["securityContext"]["fsGroup"], 65534)
        security = self.container["securityContext"]
        self.assertIs(security["readOnlyRootFilesystem"], True)
        self.assertIs(security["allowPrivilegeEscalation"], False)
        self.assertEqual(security["capabilities"], {"drop": ["ALL"]})
        self.assertIn("limits", self.container["resources"])
        self.assertRegex(self.container["image"], r"@sha256:[0-9a-f]{64}$")

    def test_volume_root_is_mounted_without_sub_path(self):
        (mount,) = [m for m in self.container["volumeMounts"] if m["name"] == "weights"]
        self.assertEqual(mount, {"name": "weights", "mountPath": "/weights"})
        (volume,) = [v for v in self.pod["volumes"] if v["name"] == "weights"]
        self.assertEqual(volume["persistentVolumeClaim"], {"claimName": "model-weights"})

    def test_network_allows_only_dns_and_https_to_listed_hosts(self):
        self.assertEqual(self.objects["NetworkPolicy"]["spec"]["policyTypes"], ["Ingress"])
        self.assertEqual(self.objects["NetworkPolicy"]["spec"]["ingress"], [])
        dns, https = self.objects["CiliumNetworkPolicy"]["spec"]["egress"]
        self.assertEqual({p["port"] for p in dns["toPorts"][0]["ports"]}, {"53"})
        self.assertEqual(https["toPorts"], [{"ports": [{"port": "443", "protocol": "TCP"}]}])
        self.assertEqual(set(https), {"toFQDNs", "toPorts"})
        self.assertIn({"matchName": "huggingface.co"}, https["toFQDNs"])
        labels = self.objects["Job"]["spec"]["template"]["metadata"]["labels"]
        for kind in ("NetworkPolicy", "CiliumNetworkPolicy"):
            spec = self.objects[kind]["spec"]
            selector = spec.get("podSelector", spec.get("endpointSelector"))["matchLabels"]
            self.assertLessEqual(selector.items(), labels.items())

    def test_job_name_changes_with_the_content_and_stays_short(self):
        name = self.objects["Job"]["metadata"]["name"]
        sums = SUMS.replace("a" * 64, "c" * 64)
        other = render({"sha256": hashlib.sha256(sums.encode()).hexdigest()}, sums=sums)
        self.assertNotEqual(name, other["Job"]["metadata"]["name"])
        resources = render({"resources": {"limits": {"memory": "1Gi"}}})
        self.assertNotEqual(name, resources["Job"]["metadata"]["name"])
        long = render({"name": "a" * 63})["Job"]["metadata"]["name"]
        self.assertLessEqual(len(long), 63)

    def test_numeric_model_name_stays_a_string_label(self):
        labels = render({"name": "123"})["Job"]["metadata"]["labels"]
        self.assertEqual(labels["app.kubernetes.io/instance"], "123")

    def test_invalid_input_is_rejected(self):
        for override, message in (
            ({"sha256": "0" * 64}, "sha256"),
            ({"revision": "main"}, "revision"),
            ({"name": "../x"}, "name"),
            ({"sourceRepo": None}, "sourceRepo"),
            ({"sourceRepo": "org/repo/../x"}, "sourceRepo"),
            ({"endpoint": "http://huggingface.co"}, "endpoint"),
            ({"engine": "simulator"}, "simulator"),
            ({"claimName": ""}, "claimName"),
        ):
            with self.subTest(override=override):
                result = helm(copy.deepcopy(override))
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(message, result.stderr)

CATALOG = CHART.parent / "catalog" / "prod"


def template(chart, *values):
    args = ["helm", "template", "release", str(chart), "--namespace", "models"]
    for path in values:
        args += ["-f", str(path)]
    result = subprocess.run(args, capture_output=True, text=True)
    if result.returncode:
        raise AssertionError(result.stderr)
    return [o for o in yaml.safe_load_all(result.stdout) if o]


class ProdWeightsTest(unittest.TestCase):
    """Each prod record has values that render its Job against the one shared claim."""

    @classmethod
    def setUpClass(cls):
        cls.records = {p.stem: yaml.safe_load(p.read_text(encoding="utf-8")) for p in sorted(CATALOG.glob("*.yaml"))}
        (cls.claim,) = template(CHART / "claim")

    def job_objects(self, name):
        return template(CHART, CATALOG / f"{name}.yaml", CHART / "prod" / f"{name}.yaml")

    def test_every_record_has_values_with_its_checksum_list(self):
        for name, record in self.records.items():
            with self.subTest(name):
                values = yaml.safe_load((CHART / "prod" / f"{name}.yaml").read_text(encoding="utf-8"))
                listing = (CHART / "sums" / f"{record['model']}.sha256").read_bytes()
                self.assertEqual(values, {"sums": listing.decode()})
                self.assertEqual(hashlib.sha256(values["sums"].encode()).hexdigest(), record["sha256"])

    def test_claim_is_shared_and_survives_a_sync(self):
        self.assertEqual(self.claim["kind"], "PersistentVolumeClaim")
        self.assertEqual(self.claim["spec"]["accessModes"], ["ReadWriteMany"])
        self.assertEqual(self.claim["spec"]["storageClassName"], "csi-mounted-fs-path-sc")
        self.assertEqual(
            self.claim["metadata"]["annotations"]["argocd.argoproj.io/sync-options"], "Prune=false,Delete=false"
        )

    def test_job_and_server_use_the_declared_claim(self):
        name_of_claim = self.claim["metadata"]["name"]
        for name in self.records:
            with self.subTest(name):
                objects = self.job_objects(name)
                self.assertNotIn("PersistentVolumeClaim", [o["kind"] for o in objects])
                server = template(CHART.parent / "chart", CATALOG / f"{name}.yaml")
                for kind, found in (("Job", objects), ("Deployment", server)):
                    (workload,) = [o for o in found if o["kind"] == kind]
                    volumes = workload["spec"]["template"]["spec"]["volumes"]
                    claims = [v["persistentVolumeClaim"]["claimName"] for v in volumes if "persistentVolumeClaim" in v]
                    self.assertEqual(claims, [name_of_claim])

    def test_job_egress_is_limited_to_the_source_hosts(self):
        hosts = yaml.safe_load((CHART / "values.yaml").read_text(encoding="utf-8"))["egressFQDNs"]
        for name in self.records:
            with self.subTest(name):
                (policy,) = [o for o in self.job_objects(name) if o["kind"] == "CiliumNetworkPolicy"]
                self.assertEqual(policy["spec"]["egress"][1]["toFQDNs"], hosts)


if __name__ == "__main__":
    unittest.main()
