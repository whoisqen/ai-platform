#!/usr/bin/env python3
"""Unit tests of cost.py on recorded Prometheus responses (009 T012)."""

import io
import json
import pathlib
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime
from zoneinfo import ZoneInfo

import cost

KYIV = ZoneInfo("Europe/Kyiv")


def stamp(text):
    return int(datetime.fromisoformat(text).replace(tzinfo=KYIV).timestamp())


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
