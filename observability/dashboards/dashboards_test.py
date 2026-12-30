#!/usr/bin/env python3
"""Checks Grafana dashboards against the indicator list in observability/README.md."""

import json
import pathlib
import re
import subprocess
import sys
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
README = HERE.parent / "README.md"
ROOT = HERE.parent.parent
CHECK = ROOT / "scripts" / "checks" / "dashboard_metrics.py"
GATEWAY = "model-gateway.json"
# Every gateway query follows the three dashboard filters.
FILTERS = {
    "route": 'gen_ai_backend=~"$route"',
    "model": 'gen_ai_request_model=~"$model"',
    "department": 'department=~"$department"',
}

# Marked in the README for other scenarios, but US1 availability is not visible without them.
ALWAYS_REQUIRED = {"service.up", "service.available_replicas"}
# Labels without texts and personal data that may be shown and filtered.
SAFE_LABELS = set(
    "job instance namespace deployment model_name handler status gpu le "
    "error_type finished_reason persistentvolumeclaim pool "
    "gen_ai_backend gen_ai_request_model gen_ai_token_type department".split()
)
# Names from the metric columns that are labels, not metrics.
LABELS_IN_README = set(
    "error_type gen_ai_original_model gen_ai_response_model gen_ai_backend "
    "gen_ai_request_model gen_ai_token_type".split()
)
KEYWORDS = {"and", "or", "unless", "bool", "offset", "inf", "nan"}
LABEL_LIST = re.compile(
    r"\b(?:by|without|on|ignoring|group_left|group_right)\s*\(([^)]*)\)"
)


# Top histogram bucket in Agent Router v1.3.0: seconds and the le matcher.
CAPS = {
    "gen_ai_server_request_duration_seconds_bucket": ("81.92", "81.92"),
    "gen_ai_server_time_to_first_token_seconds_bucket": ("60", r"60(\\.0)?"),
}


def deployment_prices():
    """Hourly price of one replica: catalog gpu.count times the pool platform price."""
    text = (ROOT / "serving" / "prices.yaml").read_text(encoding="utf-8")
    default = re.search(r"^platform: (\S+)", text, re.M)[1]
    prices = {}
    for path in sorted((ROOT / "serving" / "catalog" / "prod").glob("*.yaml")):
        entry = path.read_text(encoding="utf-8")
        name = re.search(r"^name: (\S+)", entry, re.M)[1]
        pool = re.search(r"^pool: (\S+)", entry, re.M)[1]
        count = int(re.search(r"^gpu: \{count: (\d+)", entry, re.M)[1])
        line = re.search(rf"^  {pool}: \{{(.*)\}}", text, re.M)[1]
        own = re.search(r"platform: ([\w-]+)", line)
        platform = own[1] if own else default
        price = re.search(rf"^  {platform}:\n(?:    .*\n)*?    onDemand: ([\d.]+)", text, re.M)
        prices[name] = round(count * float(price[1]), 2)
    return prices


def selects(selector, deployment):
    """Whether the deployment matchers of a selector accept the name."""
    for op, value in re.findall(r'\bdeployment(=~|!~|!=|=)"([^"]*)"', selector):
        same = re.fullmatch(value, deployment) if "~" in op else value == deployment
        if bool(same) == op.startswith("!"):
            return False
    return True


def readme_indicators(text):
    """Indicator -> metrics, requirements and unverified flag across all tables."""
    found, header, previous = {}, None, set()
    for line in text.splitlines():
        if not line.startswith("|"):
            header = None
            continue
        cells = [cell.strip() for cell in line.strip("|").split("|")]
        if header is None:
            header = cells
            continue
        if header[0] != "Показник" or set(cells[0]) <= {"-"}:
            continue
        row = dict(zip(header, cells))
        metrics = set()
        for column, cell in row.items():
            if column.startswith(("Метрика", "dcgm-exporter")):
                for span in re.findall(r"`([^`]+)`", cell):
                    metrics |= set(re.findall(r"[A-Za-z_:][\w:]*", strip_braces(span)))
        metrics = {name for name in metrics if "_" in name or name in {"up", "ALERTS"}}
        metrics -= LABELS_IN_README
        if row.get("Метрика", "").startswith("той самий"):
            metrics = previous
        previous = metrics
        status = row.get("Статус", "")
        for name in re.findall(r"`([^`]+)`", cells[0]):
            item = found.setdefault(
                name, {"metrics": set(), "requirements": "", "unconfirmed": False}
            )
            item["requirements"] += " " + row.get("Вимога", "")
            if status.startswith("підтв."):
                item["metrics"] |= metrics
            elif status.startswith("не підтв.") and metrics:
                item["metrics"] |= metrics
                item["unconfirmed"] = True
    return found


def strip_braces(text):
    return re.sub(r"\{[^}]*\}", " ", text)


def query_metrics(expr):
    """Anything that is not a function, label or keyword is treated as a metric."""
    text = re.sub(r'"(?:\\.|[^"\\])*"', '""', expr)
    text = strip_braces(text)
    text = re.sub(r"\[[^\]]*\]", " ", text)
    text = LABEL_LIST.sub(" ", text)
    text = re.sub(r"\$\w+", " ", text)
    names = re.finditer(r"(?<![\w:.])[A-Za-z_:][\w:]*(?![\w:])(?!\s*\()", text)
    return {m.group() for m in names if m.group().lower() not in KEYWORDS}


def query_labels(expr):
    labels = set()
    for group in LABEL_LIST.findall(expr):
        labels |= {label.strip() for label in group.split(",") if label.strip()}
    for selector in re.findall(r"\{([^}]*)\}", expr):
        labels |= set(re.findall(r"(\w+)\s*(?:=~|!~|!=|=)", selector))
    return labels


def base_name(metric, known):
    """Histogram suffixes are allowed only for names ending in _seconds."""
    base = re.sub(r"(?<=_seconds)_(?:bucket|sum|count)$", "", metric)
    return metric if metric in known else base


def panels(items):
    for panel in items:
        if panel.get("type") == "row":
            yield from panels(panel.get("panels", []))
        else:
            yield panel


class DashboardsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.indicators = readme_indicators(README.read_text(encoding="utf-8"))
        cls.known = set().union(*(i["metrics"] for i in cls.indicators.values()))
        cls.dashboards = {
            path.name: json.loads(path.read_text(encoding="utf-8"))
            for path in sorted(HERE.glob("*.json"))
        }
        cls.panels = [p for d in cls.dashboards.values() for p in panels(d["panels"])]

    def declared(self, panel):
        names = re.findall(r"[a-z]+\.[a-z0-9_]+", panel.get("description", ""))
        return [name for name in names if name in self.indicators]

    def test_parser_finds_unknown_metric(self):
        expr = 'sum by (job) (rate(made_up_total{a="b"}[5m])) / up or vector(0)'
        self.assertEqual(query_metrics(expr), {"made_up_total", "up"})
        self.assertNotIn("made_up_total", self.known)
        self.assertNotIn("gen_ai_original_model", self.known)

    def test_dashboards_exist(self):
        self.assertTrue(self.dashboards, "no *.json dashboards")

    def test_dashboard_identity(self):
        uids = [d.get("uid") for d in self.dashboards.values()]
        self.assertTrue(all(uids))
        self.assertEqual(len(uids), len(set(uids)))
        for name, dashboard in self.dashboards.items():
            self.assertTrue(dashboard.get("title"), name)
            ids = [p["id"] for p in panels(dashboard["panels"])]
            self.assertEqual(len(ids), len(set(ids)), name)

    def test_only_prometheus_panels(self):
        for dashboard in self.dashboards.values():
            for variable in dashboard.get("templating", {}).get("list", []):
                if variable["type"] == "datasource":
                    self.assertEqual(variable["query"], "prometheus")
                    continue
                self.assertEqual(variable["type"], "query", variable["name"])
                self.assertEqual(variable["datasource"]["uid"], "${datasource}")
                metric, label = re.fullmatch(
                    r"label_values\((\w+), (\w+)\)", variable["query"]
                ).groups()
                self.assertIn(base_name(metric, self.known), self.known)
                self.assertIn(label, SAFE_LABELS)
        for panel in self.panels:
            self.assertIn(panel["type"], {"timeseries", "stat"}, panel["title"])
            for source in [panel] + panel["targets"]:
                self.assertEqual(
                    source["datasource"],
                    {"type": "prometheus", "uid": "${datasource}"},
                    panel["title"],
                )

    def test_queries_use_listed_metrics(self):
        for panel in self.panels:
            declared = self.declared(panel)
            self.assertTrue(declared, f"{panel['title']}: no indicator in description")
            allowed = set().union(*(self.indicators[n]["metrics"] for n in declared))
            self.assertTrue(panel["targets"], panel["title"])
            for target in panel["targets"]:
                used = {base_name(m, allowed) for m in query_metrics(target["expr"])}
                self.assertTrue(used, target["expr"])
                self.assertEqual(used - allowed, set(), panel["title"])

    def test_no_unsafe_labels(self):
        for panel in self.panels:
            for target in panel["targets"]:
                legend = re.findall(r"\{\{\s*(\w+)\s*\}\}", target["legendFormat"])
                labels = query_labels(target["expr"]) | set(legend)
                self.assertEqual(labels - SAFE_LABELS, set(), panel["title"])

    def test_unconfirmed_indicators_are_marked(self):
        for panel in self.panels:
            if any(self.indicators[n]["unconfirmed"] for n in self.declared(panel)):
                self.assertIn("unverified", panel["description"], panel["title"])
                self.assertIn("unverified", panel["title"])

    def test_requirements_are_covered(self):
        required = ALWAYS_REQUIRED | {
            name
            for name, item in self.indicators.items()
            if "004 US1" in item["requirements"]
        }
        shown = {}
        for panel in self.panels:
            used = {
                base_name(m, self.known)
                for target in panel["targets"]
                for m in query_metrics(target["expr"])
            }
            for name in self.declared(panel):
                if used & self.indicators[name]["metrics"]:
                    shown[name] = True
        self.assertIn("gateway.error_ratio", required)
        self.assertEqual(required - set(shown), set())

    def test_every_metric_variant_is_queried(self):
        used = {
            base_name(m, self.known)
            for panel in self.panels
            for target in panel["targets"]
            for m in query_metrics(target["expr"])
        }
        for panel in self.panels:
            for name in self.declared(panel):
                missing = self.indicators[name]["metrics"] - used
                self.assertEqual(missing, set(), name)


class GatewayDashboardTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dashboard = json.loads((HERE / GATEWAY).read_text(encoding="utf-8"))
        cls.panels = list(panels(cls.dashboard["panels"]))
        cls.indicators = readme_indicators(README.read_text(encoding="utf-8"))

    def test_rows(self):
        rows = [p["title"] for p in self.dashboard["panels"] if p["type"] == "row"]
        self.assertEqual(rows, ["Overview", "Models", "Departments and cost"])

    def test_required_indicators(self):
        shown = {
            name
            for panel in self.panels
            for name in re.findall(r"[a-z]+\.[a-z_]+", panel["description"])
        }
        required = {
            "gateway." + name
            for name in (
                "requests error_ratio latency first_token tokens "
                "time_per_output_token department cost cost_by_department"
            ).split()
        }
        self.assertLessEqual(required, set(self.indicators))
        self.assertEqual(required - shown, set())

    def test_filters(self):
        variables = {v["name"]: v for v in self.dashboard["templating"]["list"]}
        self.assertEqual(set(variables), {"datasource", *FILTERS})
        for name in FILTERS:
            # ".+" would hide every series while a label is absent.
            self.assertEqual(variables[name]["allValue"], ".*", name)
        for panel in self.panels:
            for target in panel["targets"]:
                if re.search(r"gen_ai_(client|server)_", target["expr"]):
                    for matcher in FILTERS.values():
                        self.assertIn(matcher, target["expr"], panel["title"])

    def test_department_cost_uses_the_recorded_estimate(self):
        (panel,) = [p for p in self.panels if "gateway.cost_by_department" in p["description"]]
        (target,) = panel["targets"]
        self.assertEqual(query_metrics(target["expr"]), {"gateway:department_cost_dollars:hourly"})
        for name in ("route", "department"):
            self.assertIn(FILTERS[name], target["expr"])
        # the recorded series has no request model
        self.assertIn("model filter does not apply", panel["description"])

    def test_department_panels_say_what_is_not_verified(self):
        for panel in self.panels:
            if "gateway.department" in panel["description"] or "by department" in panel["title"]:
                self.assertNotIn("stays empty", panel["description"], panel["title"])
                self.assertIn("not verified on a live cluster", panel["description"], panel["title"])

    def test_token_types_are_not_double_counted(self):
        # cached_input is part of input and reasoning is part of output.
        for panel in self.panels:
            for target in panel["targets"]:
                for selector in re.findall(
                    r"gen_ai_client_token_usage_sum\{([^}]*)\}", target["expr"]
                ):
                    self.assertIn('gen_ai_token_type=~"input|output"', selector)

    def test_cost_is_labelled_estimate(self):
        costs = [p for p in self.panels if "cost" in p["title"].lower()]
        self.assertTrue(costs)
        for panel in costs:
            self.assertIn("(estimate)", panel["title"])
            self.assertIn("Method:", panel["description"])
            self.assertIn("not an invoice", panel["description"])
            self.assertEqual(panel["fieldConfig"]["defaults"]["unit"], "currencyUSD")

    def test_price_per_deployment_matches_catalog_and_prices_file(self):
        expected = deployment_prices()
        self.assertIn("deepseek", expected)
        term = re.compile(r"kube_deployment_status_replicas_ready\{([^}]*)\}\s*\* (\d+\.\d+)")
        # panels of recorded series are checked against the rule in alerts_test.py
        exprs = [
            target["expr"]
            for panel in self.panels
            if "cost" in panel["title"].lower()
            for target in panel["targets"]
            if "kube_deployment_status_replicas_ready" in target["expr"]
        ]
        self.assertTrue(exprs)
        for expr in exprs:
            terms = term.findall(expr)
            self.assertEqual(expr.count("kube_deployment_status_replicas_ready"), len(terms))
            for name, price in expected.items():
                matched = [float(v) for sel, v in terms if selects(sel, name)]
                self.assertEqual(matched, [price], f"{name}: {expr}")

    def test_histogram_caps_are_stated(self):
        for panel in self.panels:
            for metric, (cap, _) in CAPS.items():
                queries = [t["expr"] for t in panel["targets"] if metric in t["expr"]]
                if any("histogram_quantile" in q for q in queries):
                    self.assertIn(f"up to {cap} s", panel["title"])
                    self.assertIn(f"{cap} s", panel["description"], panel["title"])

    def test_share_above_histogram_caps_is_shown(self):
        exprs = [t["expr"] for p in self.panels for t in p["targets"]]
        for metric, (_, le) in CAPS.items():
            shares = [
                e
                for e in exprs
                if e.startswith("1 - ")
                and f'le=~"{le}"' in e
                and 'le="+Inf"' in e
                and e.count(metric) == 2
            ]
            self.assertEqual(len(shares), 1, metric)

    def test_uncounted_rejections_are_noted(self):
        for panel in self.panels:
            if "gateway.error_ratio" in panel["description"]:
                self.assertIn(
                    "requests rejected before routing are not counted",
                    panel["description"],
                )

    def test_consistent_units_and_layout(self):
        units = {
            "tokens": "suffix: tokens/s",
            "requests": "reqps",
            "ratio": "percentunit",
            "latency": "s",
        }
        cells = set()
        for panel in self.panels:
            title = panel["title"].lower()
            unit = panel["fieldConfig"]["defaults"]["unit"]
            for word, expected in (
                ("tokens per second", units["tokens"]),
                ("requests per second", units["requests"]),
                ("error ratio", units["ratio"]),
                ("latency", units["latency"]),
                ("time to first token", units["latency"]),
            ):
                if word in title:
                    self.assertEqual(unit, expected, title)
            pos = panel["gridPos"]
            self.assertLessEqual(pos["x"] + pos["w"], 24, title)
            area = {
                (x, y)
                for x in range(pos["x"], pos["x"] + pos["w"])
                for y in range(pos["y"], pos["y"] + pos["h"])
            }
            self.assertFalse(area & cells, title)
            cells |= area


class MetricNamesTest(unittest.TestCase):
    def run_check(self, *args):
        return subprocess.run(
            [sys.executable, "-B", str(CHECK), *args], capture_output=True, text=True
        )

    def test_every_panel_queries_an_existing_metric(self):
        done = self.run_check()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

    def test_missing_metric_fails(self):
        with tempfile.TemporaryDirectory() as folder:
            panel = {"title": "Broken", "targets": [{"expr": "rate(made_up_total[5m])"}]}
            path = pathlib.Path(folder, "broken.json")
            path.write_text(json.dumps({"panels": [{"type": "row", "panels": [panel]}]}))
            done = self.run_check(folder)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("made_up_total", done.stderr)


if __name__ == "__main__":
    unittest.main()
