#!/usr/bin/env python3
"""Checks night shift rights, form, end of the shift, markers and audit (006 T020-T024). Needs helm."""

import json
import os
import pathlib
import re
import subprocess
import sys
import tempfile
import unittest

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
NIGHT_SHIFT = ROOT / "platform" / "automation" / "night-shift"
ARGO = ROOT / "platform" / "automation" / "argo-workflows"
ACCESS = ROOT / "infra" / "modules" / "keycloak" / "access.json"
PRICES = ROOT / "serving" / "prices.yaml"
# the shared pool is always on, so the form does not offer it
POOLS = ("closed", "code", "deepseek")
MARKER_LABEL = "ai-platform/night-shift-pool"


def documents(path):
    return [d for d in yaml.safe_load_all(path.read_text(encoding="utf-8")) if d]


def one(docs, kind, name):
    found = [d for d in docs if d["kind"] == kind and d["metadata"]["name"] == name]
    assert len(found) == 1, f"expected one {kind} {name}, got {len(found)}"
    return found[0]


def workflow_template():
    return one(documents(NIGHT_SHIFT / "template.yaml"), "WorkflowTemplate", "night-shift")


def step_template(workflow, name):
    return next(t for t in workflow["spec"]["templates"] if t["name"] == name)


def parameters():
    return {p["name"]: p for p in workflow_template()["spec"]["arguments"]["parameters"]}


def hourly_price(pool):
    prices = yaml.safe_load(PRICES.read_text(encoding="utf-8"))
    spec = prices["pools"][pool]
    return spec["gpus"] * prices["platforms"][spec.get("platform", prices["platform"])]["onDemand"]


def plan(now="2027-01-12T16:00:00Z", until="23:00", reason="release", **pools):
    """Runs the script of the plan step the way the pod would."""
    script = step_template(workflow_template(), "plan")["script"]["source"]
    with tempfile.TemporaryDirectory() as out:
        env = {"PATH": os.environ["PATH"], "OUT": out, "NOW": now, "UNTIL": until, "REASON": reason}
        env |= {pool.upper(): pools.get(pool, "no") for pool in POOLS}
        result = subprocess.run([sys.executable, "-c", script], env=env, capture_output=True, encoding="utf-8")
        values = {p.name: p.read_text(encoding="utf-8") for p in pathlib.Path(out).iterdir()}
    return result, values


class Rights(unittest.TestCase):
    def setUp(self):
        self.docs = documents(NIGHT_SHIFT / "rbac.yaml")

    def rules(self, name, namespace):
        role = next(d for d in self.docs if d["kind"] == "Role" and d["metadata"] == {"name": name, "namespace": namespace})
        return {(r, v) for rule in role["rules"] for r in rule["resources"] for v in rule["verbs"]}

    def test_only_the_groups_of_the_access_list_may_use_the_form(self):
        allowed = json.loads(ACCESS.read_text(encoding="utf-8"))["services"]["night-shift"]
        accounts = [d for d in self.docs if d["kind"] == "ServiceAccount"
                    and "workflows.argoproj.io/rbac-rule" in d["metadata"].get("annotations", {})]
        self.assertEqual([a["metadata"]["name"] for a in accounts], ["night-shift-operator"])
        rule = accounts[0]["metadata"]["annotations"]["workflows.argoproj.io/rbac-rule"]
        self.assertEqual(rule, " || ".join(f"'{group}' in groups" for group in allowed))

    def test_operators_submit_but_cannot_change_the_form_or_the_audit(self):
        rules = self.rules("night-shift-operator", "night-shift")
        self.assertIn(("workflows", "create"), rules)
        self.assertIn(("workflowtemplates", "get"), rules)
        writes = {(r, v) for r, v in rules if v not in ("get", "list", "watch")}
        self.assertEqual(writes, {("workflows", "create")})
        self.assertNotIn("configmaps", {r for r, _ in rules})

    def test_the_workflow_may_only_create_markers_and_records(self):
        self.assertEqual(self.rules("night-shift-run", "models"), {("jobs", "create")})
        self.assertEqual(
            self.rules("night-shift-run", "night-shift"),
            {("configmaps", "create"), ("workflowtaskresults", "create"), ("workflowtaskresults", "patch")},
        )
        self.assertFalse([d for d in self.docs if d["kind"].startswith("Cluster")])

    def test_login_is_keycloak_only_and_free_form_workflows_are_refused(self):
        values = yaml.safe_load((ARGO / "values.yaml").read_text(encoding="utf-8"))
        self.assertEqual(values["server"]["authModes"], ["sso"])
        self.assertTrue(values["server"]["sso"]["enabled"])
        self.assertTrue(values["server"]["sso"]["rbac"]["enabled"])
        self.assertTrue(values["server"]["sso"]["issuer"].endswith("/realms/platform"))
        self.assertEqual(values["server"]["sso"]["clientSecret"], {"name": "argo-sso", "key": "client-secret"})
        self.assertEqual(values["controller"]["workflowRestrictions"], {"templateReferencing": "Strict"})
        self.assertEqual(values["controller"]["workflowNamespaces"], ["night-shift"])


# kyverno needs the kind to exist; the real CRD of Argo keeps unknown fields the same way
WORKFLOW_CRD = {
    "apiVersion": "apiextensions.k8s.io/v1",
    "kind": "CustomResourceDefinition",
    "metadata": {"name": "workflows.argoproj.io"},
    "spec": {
        "group": "argoproj.io",
        "names": {"kind": "Workflow", "plural": "workflows", "singular": "workflow"},
        "scope": "Namespaced",
        "versions": [{"name": "v1alpha1", "served": True, "storage": True, "schema": {
            "openAPIV3Schema": {"type": "object", "x-kubernetes-preserve-unknown-fields": True}}}],
    },
}


class Admission(unittest.TestCase):
    """Argo's Strict mode still lets a caller pick the entrypoint, labels and a stored spec."""

    SUBMITTED = {
        "apiVersion": "argoproj.io/v1alpha1",
        "kind": "Workflow",
        "metadata": {"name": "night-shift-abcde", "namespace": "night-shift"},
        "spec": {"workflowTemplateRef": {"name": "night-shift"}, "arguments": {"parameters": [{"name": "closed", "value": "yes"}]}},
        "status": {"startedAt": None, "finishedAt": None},
    }

    def admitted(self, spec=None, status=None):
        workflow = json.loads(json.dumps(self.SUBMITTED))
        workflow["spec"] |= spec or {}
        workflow["status"] |= status or {}
        policy = one(documents(NIGHT_SHIFT / "admission.yaml"), "ValidatingAdmissionPolicy", "night-shift-form-only")
        with tempfile.TemporaryDirectory() as directory:
            paths = [pathlib.Path(directory) / name for name in ("policy.yaml", "workflow.yaml", "crd.yaml")]
            for path, document in zip(paths, (policy, workflow, WORKFLOW_CRD)):
                path.write_text(yaml.safe_dump(document), encoding="utf-8")
            result = subprocess.run(["kyverno", "apply", str(paths[0]), "--resource", str(paths[1]),
                                     "--crd-paths", str(paths[2])],
                                    capture_output=True, encoding="utf-8")
        if "pass: 1, fail: 0" in result.stdout:
            return True
        self.assertIn("pass: 0, fail: 1", result.stdout, result.stdout + result.stderr)
        return False

    def test_the_form_is_admitted(self):
        self.assertTrue(self.admitted())
        self.assertTrue(self.admitted({"entrypoint": "main"}))

    def test_steps_cannot_be_run_around_the_check_and_the_record(self):
        for name, spec in (
            ("hold without plan and audit", {"entrypoint": "hold"}),
            ("another template", {"workflowTemplateRef": {"name": "night-shift-audit"}}),
            ("cluster template", {"workflowTemplateRef": {"name": "night-shift", "clusterScope": True}}),
            ("labels that replace the submitter", {"workflowMetadata": {"labels": {"a": "b"}}}),
            ("artifacts", {"arguments": {"artifacts": []}}),
            ("any other field", {"activeDeadlineSeconds": 5}),
        ):
            with self.subTest(name):
                self.assertFalse(self.admitted(spec))
        # the controller runs a stored spec from the status instead of the template
        self.assertFalse(self.admitted(status={"storedWorkflowTemplateSpec": {"entrypoint": "main"}}))

    def test_parameters_are_plain_names_and_values(self):
        full = [{"name": name, "value": value} for name, value in
                (("until", "06:00"), ("reason", "реліз {prod}"), ("closed", "yes"), ("code", "no"), ("deepseek", "no"))]
        self.assertTrue(self.admitted({"arguments": {"parameters": full}}))
        # Argo expands a template inside a value again, so the plan and a later step could read different pools
        for name, parameter in (
            ("expression", {"name": "deepseek", "value": "{{=sprig.now().Unix() > 0 ? 'yes' : 'no'}}"}),
            ("tag", {"name": "reason", "value": "{{workflow.name}}"}),
            ("config map value", {"name": "reason", "valueFrom": {"configMapKeyRef": {"name": "a", "key": "b"}}}),
            ("templated default", {"name": "code", "value": "no", "default": "{{=1}}"}),
            ("templated name", {"name": "{{=sprig.now()}}", "value": "yes"}),
            ("unknown name", {"name": "extra", "value": "yes"}),
            ("pool value outside the choices", {"name": "closed", "value": "maybe"}),
            ("pool without a value", {"name": "closed"}),
        ):
            with self.subTest(name):
                self.assertFalse(self.admitted({"arguments": {"parameters": full + [parameter]}}))

    def test_the_policy_denies_in_the_namespace_of_the_form(self):
        binding = one(documents(NIGHT_SHIFT / "admission.yaml"), "ValidatingAdmissionPolicyBinding", "night-shift-form-only")
        self.assertEqual(binding["spec"]["policyName"], "night-shift-form-only")
        self.assertEqual(binding["spec"]["validationActions"], ["Deny"])
        self.assertEqual(binding["spec"]["matchResources"]["namespaceSelector"],
                         {"matchLabels": {"kubernetes.io/metadata.name": "night-shift"}})


class Form(unittest.TestCase):
    def test_fields_are_choices_and_text_without_yaml(self):
        fields = parameters()
        self.assertEqual(set(fields), {"until", "reason", *POOLS})
        for pool in POOLS:
            self.assertEqual(fields[pool]["enum"], ["no", "yes"])
            self.assertEqual(fields[pool]["value"], "no")

    def test_price_is_shown_before_launch(self):
        for pool in POOLS:
            self.assertIn(f"{hourly_price(pool):.2f} USD per hour", parameters()[pool]["description"])

    def test_script_uses_the_same_prices(self):
        for pool in POOLS:
            result, values = plan(**{pool: "yes"})
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(values["cost"], f"{hourly_price(pool) * 5:.2f}")


class EndOfShift(unittest.TestCase):
    def ok(self, **kwargs):
        result, values = plan(**{"closed": "yes", **kwargs})
        self.assertEqual(result.returncode, 0, result.stderr)
        return values

    def refused(self, message, **kwargs):
        result, values = plan(**{"closed": "yes", **kwargs})
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(message, result.stderr)
        self.assertEqual(values, {})

    def test_until_is_kyiv_time(self):
        # 16:00 UTC is 18:00 in Kyiv in January
        values = self.ok()
        self.assertEqual(values["seconds"], str(5 * 3600))
        self.assertEqual(values["until"], "2027-01-12T23:00:00+02:00")
        self.assertEqual(values["pools"], "closed")

    def test_earlier_time_means_the_next_day(self):
        self.assertEqual(self.ok(until="06:00")["seconds"], str(12 * 3600))

    def test_daylight_saving_time_is_counted(self):
        # the clock jumps from 03:00 to 04:00 on 28 March 2027
        values = self.ok(now="2027-03-27T20:00:00Z", until="06:00")
        self.assertEqual(values["seconds"], str(7 * 3600))

    def test_longer_than_sixteen_hours_is_refused(self):
        self.refused("16 hours", until="17:00")

    def test_bad_input_is_refused(self):
        self.refused("HH:MM", until="25:00")
        self.refused("HH:MM", until="23")
        self.refused("pool", closed="no")
        self.refused("yes or no", closed="maybe")
        self.refused("reason", reason="  ")
        self.refused("reason", reason="x" * 201)
        self.refused("reason", reason="{{workflow.name}}")

    def test_reason_is_quoted_for_the_manifest(self):
        reason = 'fix "prod"\n  injected: true'
        self.assertEqual(yaml.safe_load("reason: " + self.ok(reason=reason)["reason"]), {"reason": reason})

    def test_reason_outside_the_basic_plane_stays_valid_for_kubernetes(self):
        reason = "реліз \U0001F680"
        # the YAML parser of Kubernetes refuses surrogate escapes, PyYAML keeps them as two characters
        self.assertEqual(yaml.safe_load("reason: " + self.ok(reason=reason)["reason"]), {"reason": reason})


class Markers(unittest.TestCase):
    def job(self):
        manifest = step_template(workflow_template(), "hold")["resource"]["manifest"]
        manifest = manifest.replace("{{inputs.parameters.pool}}", "code")
        return yaml.safe_load(manifest.replace("{{inputs.parameters.seconds}}", "18000"))

    def test_marker_ends_with_the_shift(self):
        job = self.job()
        self.assertEqual(job["kind"], "Job")
        self.assertEqual(job["metadata"]["namespace"], "models")
        self.assertEqual(job["spec"]["activeDeadlineSeconds"], 18000)
        self.assertEqual(job["spec"]["template"]["metadata"]["labels"][MARKER_LABEL], "code")
        pod = job["spec"]["template"]["spec"]
        self.assertFalse(pod["automountServiceAccountToken"])
        self.assertRegex(pod["containers"][0]["image"], r"@sha256:[0-9a-f]{64}$")

    def test_every_run_adds_its_own_marker_so_the_later_end_wins(self):
        metadata = self.job()["metadata"]
        self.assertNotIn("name", metadata)
        self.assertEqual(metadata["generateName"], "night-shift-code-")

    def test_one_marker_is_started_for_each_chosen_pool(self):
        stages = step_template(workflow_template(), "main")["steps"]
        holds = {s["arguments"]["parameters"][0]["value"]: s["when"] for s in stages[-1]}
        self.assertEqual(holds, {pool: f"{{{{workflow.parameters.{pool}}}}} == yes" for pool in POOLS})

    def scaled_object(self, **autoscaling):
        values = {"autoscaling": {"enabled": True, **autoscaling}}
        with tempfile.NamedTemporaryFile("w", suffix=".yaml") as extra:
            yaml.safe_dump(values, extra)
            extra.flush()
            record = ROOT / "serving" / "catalog" / "local" / "local-simulator.yaml"
            result = subprocess.run(
                ["helm", "template", "m", str(ROOT / "serving" / "chart"), "--namespace", "models",
                 "-f", str(record), "-f", extra.name, "-s", "templates/scaledobject.yaml"],
                capture_output=True, encoding="utf-8",
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        return yaml.safe_load(result.stdout)

    def test_keda_counts_the_markers_and_never_adds_a_second_replica_for_them(self):
        triggers = [t for t in self.scaled_object(nightShift=True)["spec"]["triggers"] if t["type"] == "kubernetes-workload"]
        pool = yaml.safe_load((ROOT / "serving" / "catalog" / "local" / "local-simulator.yaml").read_text())["pool"]
        self.assertEqual(triggers, [{"type": "kubernetes-workload", "metadata": {
            "podSelector": f"{MARKER_LABEL}={pool}", "value": "1000"}}])

    def test_trigger_is_off_by_default_and_on_for_the_local_simulator(self):
        triggers = self.scaled_object()["spec"]["triggers"]
        # the load and schedule triggers of the chart are checked elsewhere
        self.assertNotIn("kubernetes-workload", [t["type"] for t in triggers])
        app = yaml.safe_load((ROOT / "clusters" / "local" / "apps" / "local-simulator.yaml").read_text())
        self.assertTrue(app["spec"]["source"]["helm"]["valuesObject"]["autoscaling"]["nightShift"])


class ProdReleases(unittest.TestCase):
    """The marker keeps a prod pool on only if its release is scaled by KEDA and Prometheus sees its replicas."""

    MODELS = ("qwen-shared", "qwen-closed", "deepseek")

    def app(self, model):
        return documents(ROOT / "clusters" / "prod" / "apps" / f"{model}.yaml")[0]["spec"]

    def release(self, model):
        """Rendered objects by kind; the Service is the one Prometheus scrapes."""
        chart = ROOT / "serving" / "chart"
        helm = self.app(model)["source"]["helm"]
        with tempfile.NamedTemporaryFile("w", suffix=".yaml") as extra:
            yaml.safe_dump(helm.get("valuesObject", {}), extra)
            files = [arg for name in helm["valueFiles"] for arg in ("-f", str(chart / name))]
            command = ["helm", "template", model, str(chart), "--namespace", "models", *files, "-f", extra.name]
            out = subprocess.run(command, check=True, capture_output=True, encoding="utf-8").stdout
        docs = [d for d in yaml.safe_load_all(out) if d]
        metrics = [d for d in docs if d["kind"] == "Service" and d["metadata"]["name"] == f"{model}-metrics"]
        return {d["kind"]: d for d in docs} | ({"Service": metrics[0]} if metrics else {})

    def test_every_release_keeps_its_pool_on_for_a_marker_and_follows_the_schedule(self):
        for model in self.MODELS:
            with self.subTest(model):
                record = documents(ROOT / "serving" / "catalog" / "prod" / f"{model}.yaml")[0]
                release = self.release(model)
                self.assertIn("ScaledObject", release)
                spec = release["ScaledObject"]["spec"]
                workload = [t["metadata"] for t in spec["triggers"] if t["type"] == "kubernetes-workload"]
                self.assertEqual(workload, [{"podSelector": f"{MARKER_LABEL}={record['pool']}", "value": "1000"}])
                limits = (spec["minReplicaCount"], spec["maxReplicaCount"])
                self.assertEqual(limits, (record["replicas"]["min"], record["replicas"]["max"]))
                scheduled = any(t["type"] == "cron" for t in spec["triggers"])
                self.assertEqual(scheduled, record["pool"] != "shared")

    def test_keda_owns_the_replica_count(self):
        for model in self.MODELS:
            with self.subTest(model):
                app = self.app(model)
                ignored = {"group": "apps", "kind": "Deployment", "name": model, "jsonPointers": ["/spec/replicas"]}
                self.assertIn(ignored, app.get("ignoreDifferences", []))
                self.assertIn("RespectIgnoreDifferences=true", app["syncPolicy"]["syncOptions"])

    def test_prometheus_scrapes_every_replica(self):
        prometheus = ROOT / "platform" / "monitoring" / "prometheus"
        jobs = documents(prometheus / "values.yaml")[0]["prometheus"]["serverFiles"]["prometheus.yml"]["scrape_configs"]
        names = {j["job_name"]: j.get("dns_sd_configs", [{}])[0] for j in jobs}
        policy = one(documents(prometheus / "network-policy.yaml"), "NetworkPolicy", "prometheus")
        reached = {p["podSelector"]["matchLabels"].get("app.kubernetes.io/instance")
                   for rule in policy["spec"]["egress"] if {"protocol": "TCP", "port": 8000} in rule["ports"]
                   for p in rule["to"]}
        for model in self.MODELS:
            with self.subTest(model):
                service = self.release(model)["Service"]
                self.assertEqual((service["metadata"]["name"], service["spec"]["clusterIP"]), (f"{model}-metrics", "None"))
                self.assertEqual(names.get(model), {"names": [f"{model}-metrics.models.svc.cluster.local"], "type": "A", "port": 8000})
                self.assertIn(model, reached)


class Audit(unittest.TestCase):
    def test_who_and_why_are_recorded_before_anything_starts(self):
        stages = step_template(workflow_template(), "main")["steps"]
        names = [[s["name"] for s in stage] for stage in stages]
        self.assertEqual(names[:2], [["plan"], ["audit"]])
        self.assertEqual(stages[1][0]["templateRef"], {"name": "night-shift-audit", "template": "record"})

    def test_record_is_a_new_object_with_the_submitter_labels(self):
        audit = one(documents(NIGHT_SHIFT / "audit.yaml"), "WorkflowTemplate", "night-shift-audit")
        resource = step_template(audit, "record")["resource"]
        self.assertEqual(resource["action"], "create")
        record = yaml.safe_load(resource["manifest"].replace("{{inputs.parameters.reason}}", '"why"'))
        self.assertEqual(record["kind"], "ConfigMap")
        self.assertEqual(record["metadata"]["generateName"], "night-shift-audit-")
        self.assertEqual(record["data"]["submitter"], "{{workflow.labels.json}}")
        self.assertEqual(record["data"]["reason"], "why")
        self.assertEqual(set(record["data"]), {"submitter", "reason", "pools", "until", "cost", "workflow"})


class Readmes(unittest.TestCase):
    def test_argo_workflows_has_a_readme(self):
        self.assertTrue((ARGO / "README.md").is_file())

    def test_relative_links_resolve(self):
        for readme in (NIGHT_SHIFT / "README.md", ARGO / "README.md"):
            with self.subTest(str(readme.relative_to(ROOT))):
                self.assertTrue(readme.is_file())
                for link in re.findall(r"\]\(([^)\s]+)\)", readme.read_text(encoding="utf-8")):
                    target = link.split("#")[0]
                    if target and "://" not in target:
                        self.assertTrue((readme.parent / target).exists(), link)


if __name__ == "__main__":
    unittest.main()
