#!/usr/bin/env python3
"""Checks alert rules against the list in observability/README.md and runs promtool."""

import pathlib
import re
import subprocess
import sys
import unittest
from urllib.parse import unquote, urldefrag

import yaml

HERE = pathlib.Path(__file__).resolve().parent
ALERTS = HERE.parent
sys.path.insert(0, str(ALERTS.parent / "dashboards"))
sys.dont_write_bytecode = True

from dashboards_test import (  # noqa: E402
    README,
    SAFE_LABELS,
    query_labels,
    query_metrics,
    readme_indicators,
    deployment_prices,
    selects,
)

REPO = "https://github.com/whoisqen/ai-platform/blob/main/"
RUNBOOKS = REPO + "docs/runbooks/"
ROOT = ALERTS.parent.parent
# Labels for filtering and grouping that the dashboards do not have.
QUERY_LABELS = SAFE_LABELS | {"service", "cronjob", "pool", "statefulset", "pod"}
QUERY_LABELS |= {"condition", "owner_kind", "owner_name", "poddisruptionbudget"}
# The department is a group name from the verified token, never an employee (004 FR-016).
QUERY_LABELS |= {"department", "gen_ai_backend", "gen_ai_token_type"}
QUERY_LABELS |= {"scaledObject", "scaler"}
# node name of dcgm-exporter and of kube-state-metrics, and the pool label of a GPU node
QUERY_LABELS |= {"Hostname", "node", "label_ai_platform_pool"}
SHOWN_LABELS = {"namespace", "service", "instance", "gpu"}


def anchors(text):
    """Heading anchors as GitHub builds them (without duplicates and HTML)."""
    body = re.sub(r"^```.*?^```", "", text, flags=re.MULTILINE | re.DOTALL)
    headings = re.findall(r"^#{1,6} +(.+?) *$", body, re.MULTILINE)
    return {re.sub(r"[^\w\- ]", "", h.lower()).replace(" ", "-") for h in headings}


def broken_link(url):
    """The reason a link to a repository file leads nowhere, or None."""
    page, fragment = urldefrag(url)
    path = ROOT / page.removeprefix(REPO)
    if not path.is_file():
        return f"no file {page.removeprefix(REPO)}"
    if fragment and unquote(fragment) not in anchors(path.read_text(encoding="utf-8")):
        return f"no anchor #{fragment}"
    return None


class AlertsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.files = sorted(ALERTS.glob("*.yaml"))
        rules = [
            rule
            for path in cls.files
            for group in yaml.safe_load(path.read_text(encoding="utf-8"))["groups"]
            for rule in group["rules"]
        ]
        cls.alerts = [r for r in rules if "alert" in r]
        cls.records = {r["record"] for r in rules if "record" in r}
        cls.exprs = [r["expr"] for r in rules]
        cls.indicators = readme_indicators(README.read_text(encoding="utf-8"))

    def test_rules_exist(self):
        self.assertLessEqual({"backup.yaml", "platform.yaml"}, {p.name for p in self.files})

    def test_alerts_are_named_by_indicator(self):
        for rule in self.alerts:
            self.assertIn(rule["alert"], self.indicators)

    def test_only_listed_metrics_and_labels(self):
        known = set().union(*(i["metrics"] for i in self.indicators.values()))
        for expr in self.exprs:
            self.assertEqual(query_metrics(expr) - known - self.records, set(), expr)
            self.assertEqual(query_labels(expr) - QUERY_LABELS, set(), expr)

    def test_runbook_and_safe_annotations(self):
        for rule in self.alerts:
            name = rule["alert"]
            annotations = rule["annotations"]
            self.assertTrue(annotations["runbook_url"].startswith(RUNBOOKS), name)
            self.assertTrue(urldefrag(annotations["runbook_url"]).url.endswith(".md"), name)
            # the service grouping label is set by the rule or by its expression
            grouped = "service" in rule.get("labels", {}) or "(namespace, service)" in rule["expr"]
            self.assertTrue(grouped, name)
            text = " ".join([*annotations.values(), *rule.get("labels", {}).values()])
            for template in re.findall(r"\{\{(.*?)\}\}", text):
                self.assertIn(
                    template.strip(),
                    {f"$labels.{label}" for label in SHOWN_LABELS},
                    name,
                )

    def test_runbooks_exist(self):
        for rule in self.alerts:
            with self.subTest(rule["alert"]):
                self.assertIsNone(broken_link(rule["annotations"]["runbook_url"]))

    def test_broken_link_is_detected(self):
        page = REPO + "docs/ownership.md"
        self.assertIsNone(broken_link(REPO + "specs/004-observability-backup/spec.md#edge-cases"))
        self.assertIsNotNone(broken_link(page + "#no-such-anchor"))
        self.assertIsNotNone(broken_link(REPO + "docs/runbooks/no-such.md"))

    def test_unconfirmed_parts_are_marked(self):
        for rule in self.alerts:
            unconfirmed = 'pool!="' in rule["expr"] or "cronjob=~" in rule["expr"]
            unconfirmed |= "gpu:utilization:ratio" in rule["expr"]
            if unconfirmed:
                self.assertIn("unverified", rule["annotations"]["description"])

    def test_holidays_follow_the_schedule(self):
        schedule = yaml.safe_load((ROOT / "serving" / "schedule.yaml").read_text(encoding="utf-8"))["schedule"]
        expected = {int(day.replace("-", "")) for day in schedule["calendar"]["holidays"]}
        lists = [{int(day) for day in re.findall(r"!= (20\d{6})", expr)} for expr in self.exprs]
        lists = [days for days in lists if days]
        self.assertTrue(lists)
        for days in lists:
            self.assertEqual(days, expected)

    def test_cost_rule_prices_match_catalog_and_prices_file(self):
        rules = yaml.safe_load((ALERTS / "cost-estimate.yaml").read_text(encoding="utf-8"))
        rules = [r for group in rules["groups"] for r in group["rules"]]
        (expr,) = [r["expr"] for r in rules if r.get("record") == "gateway:deployment_cost_dollars:hourly"]
        terms = re.findall(r"kube_deployment_status_replicas_ready\{([^}]*)\}\s*\* (\d+\.\d+)", expr)
        self.assertEqual(expr.count("kube_deployment_status_replicas_ready"), len(terms))
        for name, price in deployment_prices().items():
            self.assertEqual([float(v) for sel, v in terms if selects(sel, name)], [price], name)

    def test_cost_rule_backends_are_catalog_deployments(self):
        # The rule joins the gateway backend name to the Deployment name; a mismatch would drop the cost silently.
        routes = yaml.safe_load((ROOT / "apps" / "gateway" / "routes.yaml").read_text(encoding="utf-8"))
        self.assertEqual(set(routes["departments"]["backends"]), set(deployment_prices()))

    def test_only_idle_spend_pages_at_night(self):
        paged = {r["alert"] for r in self.alerts if r.get("labels", {}).get("night_page")}
        self.assertEqual(paged, {"gpu.idle_at_night", "cost.pool_off_schedule"})

    def test_promtool(self):
        rules = [str(p) for p in self.files]
        tests = [str(p) for p in sorted(HERE.glob("*_test.yaml"))]
        self.assertTrue(rules and tests)
        for command in (["check", "rules", *rules], ["test", "rules", *tests]):
            done = subprocess.run(["promtool", *command], capture_output=True, text=True)
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)


if __name__ == "__main__":
    unittest.main()
