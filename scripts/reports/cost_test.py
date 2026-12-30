#!/usr/bin/env python3
"""Unit tests of cost.py on recorded Prometheus responses (009 T012)."""

import io
import json
import pathlib
import re
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import date, datetime
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

import yaml

import cost

KYIV = ZoneInfo("Europe/Kyiv")


def stamp(text):
    return int(datetime.fromisoformat(text).replace(tzinfo=KYIV).timestamp())


def minutes_between(start, end):
    minutes = [int(value[:2]) * 60 + int(value[3:]) for value in (start, end)]
    return minutes[1] - minutes[0]


def series(deployment, start, minutes, replicas):
    values = [[start + 60 * i, str(replicas)] for i in range(minutes)]
    return {"metric": {"namespace": "models", "deployment": deployment}, "values": values}


def response(*result):
    return {"status": "success", "data": {"resultType": "matrix", "result": list(result)}}


class CostTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rates = cost.rates(cost.load_prices())

    def test_server_prices_per_pool(self):
        self.assertEqual(
            {pool: round(price, 2) for pool, price in self.rates.items()},
            {"shared": 1.8, "closed": 1.8, "code": 1.8, "deepseek": 43.2},
        )

    def test_alert_rules_use_the_same_prices_and_schedule(self):
        root = pathlib.Path(__file__).resolve().parents[2]
        text = (root / "observability" / "alerts" / "cost.yaml").read_text(encoding="utf-8")
        rules = [r for g in yaml.safe_load(text)["groups"] for r in g["rules"]]
        prices = {r["labels"]["pool"]: float(r["expr"].rsplit("*", 1)[1])
                  for r in rules if r.get("record") == "pool_cost:usd_per_hour"}
        self.assertEqual(prices, {pool: round(price, 2) for pool, price in self.rates.items()})
        schedule = yaml.safe_load((root / "serving" / "schedule.yaml").read_text(encoding="utf-8"))["schedule"]
        day = {}
        for pool, plan in schedule["pools"].items():
            if "starts" not in plan:
                continue
            steps = [(s["at"], s["replicas"]) for s in plan["starts"]] + [(schedule["dayEnd"], 0)]
            day[pool] = sum(minutes_between(a, b) / 60 * n for (a, n), (b, _) in zip(steps, steps[1:])) * self.rates[pool]
        forecast = next(r["expr"] for r in rules if r.get("record") == "pool_cost:month_forecast_usd")
        self.assertIn(f"883.8 * (", forecast)
        self.assertEqual(round(sum(day.values()), 1), 883.8)
        self.assertIn("+ 43.2 * (days_in_month", forecast)
        self.assertEqual(round(24 * self.rates["shared"] * schedule["pools"]["shared"]["always"], 1), 43.2)
        holidays = [date.fromisoformat(d) for d in schedule["calendar"]["holidays"]]
        weekdays = {int(d.strftime("%Y%m%d")) for d in holidays if d.weekday() < 5 and d.day > 1}
        self.assertEqual({int(d) for d in re.findall(r"< bool (20\d{6})", forecast)}, weekdays)

    def test_make_test_cost_runs_the_alert_rule_tests(self):
        root = pathlib.Path(__file__).resolve().parents[2]
        # quickstart: `make test-cost` shows that the notification arrives, so the promtool cases must run
        recipe = subprocess.run(["make", "-n", "test-cost"], cwd=root, capture_output=True, text=True, check=True)
        self.assertIn("observability/alerts/tests/alerts_test.py", recipe.stdout)

    def test_hours_and_cost_by_pool(self):
        start = stamp("2027-01-13 07:00")
        data = response(series("deepseek", start, 150, 1), series("qwen-closed", start, 60, 2))
        rows = {(r["day"], r["pool"]): r for r in cost.report(data, self.rates, 60)["rows"]}
        self.assertEqual(rows["2027-01-13", "deepseek"]["hours"], 2.5)
        self.assertEqual(rows["2027-01-13", "deepseek"]["usd"], 108.0)
        self.assertEqual(rows["2027-01-13", "closed"]["usd"], 3.6)

    def test_releases_of_one_model_share_a_pool_and_other_deployments_are_ignored(self):
        start = stamp("2027-01-13 12:00")
        data = response(series("deepseek", start, 60, 1), series("deepseek-next", start, 60, 1),
                        series("local-simulator", start, 60, 3))
        rows = cost.report(data, self.rates, 60)["rows"]
        self.assertEqual([(r["pool"], r["hours"]) for r in rows], [("deepseek", 2.0)])

    def test_days_are_kyiv_days_and_gaps_are_shown(self):
        data = response(series("qwen-shared", stamp("2027-01-13 23:30"), 60, 1))
        result = cost.report(data, self.rates, 60)
        self.assertEqual([r["day"] for r in result["rows"]], ["2027-01-13", "2027-01-14"])
        self.assertEqual(result["covered_hours"], {"2027-01-13": 0.5, "2027-01-14": 0.5})
        self.assertEqual(result["updated"], "2027-01-14T00:29:00+02:00")

    def test_no_samples_is_an_error_not_zero(self):
        with self.assertRaises(cost.ReportError):
            cost.report(response(), self.rates, 60)
        with self.assertRaises(cost.ReportError):
            cost.report({"status": "error", "error": "boom"}, self.rates, 60)

    def test_a_window_is_not_billed_one_step_too_long(self):
        def prometheus(url, timeout):
            query = {key: float(value[0]) for key, value in parse_qs(urlsplit(url).query).items() if key != "query"}
            # query_range returns both ends of the range
            count = int((query["end"] - query["start"]) // query["step"]) + 1
            values = [[query["start"] + query["step"] * i, "1"] for i in range(count)]
            data = response({"metric": {"deployment": "qwen-shared"}, "values": values})
            return io.BytesIO(json.dumps(data).encode())

        for step in ("60", "3600"):
            output = io.StringIO()
            with patch("urllib.request.urlopen", prometheus), redirect_stdout(output):
                self.assertEqual(cost.main(["--prometheus", "http://prometheus", "--step", step]), 0)
            self.assertEqual(sum(row["hours"] for row in json.loads(output.getvalue())["rows"]), 24, step)

    def test_command_line_prints_json(self):
        with tempfile.TemporaryDirectory() as directory:
            path = pathlib.Path(directory) / "samples.json"
            path.write_text(json.dumps(response(series("qwen-code", stamp("2027-01-13 12:00"), 60, 1))))
            output = io.StringIO()
            with redirect_stdout(output):
                self.assertEqual(cost.main(["--input", str(path)]), 0)
            self.assertEqual(json.loads(output.getvalue())["total_usd"], 1.8)
            errors = io.StringIO()
            with redirect_stderr(errors):
                self.assertEqual(cost.main(["--input", str(path) + ".missing"]), 1)
            self.assertIn("cost:", errors.getvalue())


if __name__ == "__main__":
    unittest.main()
