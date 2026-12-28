#!/usr/bin/env python3
"""Перевіряє панелі Grafana за переліком показників observability/README.md."""

import json
import pathlib
import re
import unittest

HERE = pathlib.Path(__file__).resolve().parent
README = HERE.parent / "README.md"

# Позначені в README іншими сценаріями, але без них не видно доступності з US1.
ALWAYS_REQUIRED = {"service.up", "service.available_replicas"}
# Мітки без текстів і персональних даних, які можна показувати й фільтрувати.
SAFE_LABELS = set(
    "job instance namespace deployment model_name handler status gpu le "
    "error_type finished_reason persistentvolumeclaim".split()
)
# Назви з колонок метрик, які є мітками, а не метриками.
LABELS_IN_README = set(
    "error_type gen_ai_original_model gen_ai_response_model gen_ai_backend".split()
)
KEYWORDS = {"and", "or", "unless", "bool", "offset", "inf", "nan"}
LABEL_LIST = re.compile(
    r"\b(?:by|without|on|ignoring|group_left|group_right)\s*\(([^)]*)\)"
)


def readme_indicators(text):
    """Показник -> метрики, вимоги та непідтвердженість за всіма таблицями."""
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
    """Усе, що не є функцією, міткою чи ключовим словом, вважається метрикою."""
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
    """Суфікси гістограм дозволені лише для назв на _seconds."""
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
        names = re.findall(r"[a-z]+\.[a-z_]+", panel.get("description", ""))
        return [name for name in names if name in self.indicators]

    def test_parser_finds_unknown_metric(self):
        expr = 'sum by (job) (rate(made_up_total{a="b"}[5m])) / up or vector(0)'
        self.assertEqual(query_metrics(expr), {"made_up_total", "up"})
        self.assertNotIn("made_up_total", self.known)
        self.assertNotIn("gen_ai_original_model", self.known)

    def test_dashboards_exist(self):
        self.assertTrue(self.dashboards, "немає жодної панелі *.json")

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
                self.assertEqual(variable["type"], "datasource")
                self.assertEqual(variable["query"], "prometheus")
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
            self.assertTrue(declared, f"{panel['title']}: немає показника в description")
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
                self.assertIn("не підтв.", panel["description"], panel["title"])
                self.assertIn("не підтверджено", panel["title"])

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


if __name__ == "__main__":
    unittest.main()
