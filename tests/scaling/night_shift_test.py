#!/usr/bin/env python3
"""Checks night shift rights, form, end of the shift, markers and audit (006 T020-T024). Needs helm."""

import json
import os
import pathlib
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
        self.assertEqual([t["type"] for t in triggers], ["prometheus"])
        app = yaml.safe_load((ROOT / "clusters" / "local" / "apps" / "local-simulator.yaml").read_text())
        self.assertTrue(app["spec"]["source"]["helm"]["valuesObject"]["autoscaling"]["nightShift"])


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


if __name__ == "__main__":
    unittest.main()
