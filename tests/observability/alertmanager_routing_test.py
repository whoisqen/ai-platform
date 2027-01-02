#!/usr/bin/env python3
"""Checks who is notified and when (004 T014, US2): the routing tree of the chart evaluated at chosen instants."""

import datetime
import pathlib
import re
import sys
import unittest
import zoneinfo

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
CHART = ROOT / "platform" / "monitoring" / "alertmanager"
SCHEDULE = ROOT / "serving" / "schedule.yaml"
KYIV = zoneinfo.ZoneInfo("Europe/Kyiv")
DAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]


def load(name):
    return yaml.safe_load((CHART / name).read_text(encoding="utf-8"))


def minutes(text):
    hours, rest = text.split(":")
    return int(hours) * 60 + int(rest)


def within(value, ranges, names=None):
    """Matches a number against Alertmanager ranges such as '5', '1:3' or 'monday:friday'."""
    for item in ranges:
        first, _, last = str(item).partition(":")
        low, high = (names.index(n) if names else int(n) for n in (first, last or first))
        if low <= value <= high:
            return True
    return False


def interval_contains(spec, moment):
    unknown = set(spec) - {"times", "weekdays", "days_of_month", "months", "years", "location"}
    assert not unknown, f"unsupported interval keys {unknown}"
    local = moment.astimezone(zoneinfo.ZoneInfo(spec["location"]))
    now = local.hour * 60 + local.minute
    if "times" in spec and not any(minutes(t["start_time"]) <= now < minutes(t["end_time"]) for t in spec["times"]):
        return False
    checks = (("weekdays", local.weekday(), DAYS), ("days_of_month", local.day, None),
              ("months", local.month, None), ("years", local.year, None))
    return all(within(value, spec[key], names) for key, value, names in checks if key in spec)


class Routing:
    def __init__(self, config):
        self.route = config["route"]
        self.intervals = {i["name"]: i["time_intervals"] for i in config["time_intervals"]}

    def active(self, names, moment):
        return any(interval_contains(spec, moment) for name in names for spec in self.intervals[name])

    def matches(self, route, labels):
        for matcher in route.get("matchers", []):
            parsed = re.fullmatch(r'(\w+)="([^"]*)"', matcher)
            assert parsed, f"unsupported matcher {matcher}"
            if labels.get(parsed.group(1), "") != parsed.group(2):
                return False
        return True

    def notified(self, labels, moment):
        """Returns receivers in the way Alertmanager does: a muted route still consumes the alert."""
        children = [r for r in self.route["routes"] if self.matches(r, labels)]
        if not children:
            return [self.route["receiver"]]
        found = []
        for route in children:
            assert "routes" not in route, "nested routes are not evaluated here"
            muted = self.active(route.get("mute_time_intervals", []), moment)
            times = route.get("active_time_intervals")
            if not muted and (times is None or self.active(times, moment)):
                found.append(route["receiver"])
            if not route.get("continue"):
                break
        return found


def at(text):
    return datetime.datetime.fromisoformat(text).replace(tzinfo=KYIV)


DOWN = {"alertname": "service.up", "service": "gateway"}
BACKUP = {"alertname": "backup.job_last_success", "service": "backup"}
GPU = {"alertname": "gpu.idle_at_night", "service": "gpu", "night_page": "true"}


class RoutingTest(unittest.TestCase):
    def setUp(self):
        self.config = load("values.yaml")["alertmanager"]["config"]
        self.routing = Routing(self.config)
        self.schedule = yaml.safe_load(SCHEDULE.read_text(encoding="utf-8"))["schedule"]

    def assert_notified(self, labels, when, *receivers):
        for moment in when:
            with self.subTest(alert=labels["alertname"], at=moment):
                self.assertEqual(self.routing.notified(labels, at(moment)), list(receivers))

    def test_working_hours_go_to_on_call(self):
        # Wednesday in winter time, Monday in summer time, both edges.
        when = ["2027-01-13T07:00", "2027-01-13T07:50", "2027-01-13T18:59", "2027-07-05T12:00"]
        for labels in (DOWN, BACKUP):
            self.assert_notified(labels, when, "on-call")

    def test_outside_working_hours_becomes_a_jira_task(self):
        # Night, both edges, weekend, holidays on a weekday.
        when = ["2027-01-13T03:00", "2027-01-13T06:59", "2027-01-13T19:00", "2027-01-16T12:00",
                "2027-01-17T12:00", "2027-01-01T12:00", "2027-03-08T12:00"]
        for labels in (DOWN, BACKUP):
            self.assert_notified(labels, when, "jira")

    def test_idle_gpu_wakes_on_call(self):
        self.assert_notified(GPU, ["2027-01-13T03:00", "2027-01-16T12:00", "2027-01-01T23:00"], "on-call")

    def test_grouped_by_service(self):
        self.assertEqual(self.config["route"]["group_by"], ["service"])
        for route in self.config["route"]["routes"]:
            self.assertNotIn("group_by", route)

    def test_no_long_delays(self):
        route = self.config["route"]
        self.assertLessEqual(int(route["group_wait"].removesuffix("s")), 30)
        self.assertEqual(route["group_interval"], "1m")

    def test_calendar_matches_the_gpu_schedule(self):
        intervals = self.routing.intervals
        (working,) = intervals["working-hours"]
        self.assertEqual(working["location"], self.schedule["timezone"])
        self.assertEqual(working["weekdays"], ["monday:friday"])
        self.assertEqual([d[:3] for d in DAYS[:5]], self.schedule["workdays"])
        # On-call must see a model that is not ready at 07:50 (006 US1.3), so the day starts with the first pool.
        first = min(s["at"] for pool in self.schedule["pools"].values() for s in pool.get("starts", []))
        self.assertEqual(working["times"], [{"start_time": first, "end_time": self.schedule["dayEnd"]}])
        holidays = sorted(
            datetime.date(int(i["years"][0]), int(i["months"][0]), int(i["days_of_month"][0])).isoformat()
            for i in intervals["holidays"]
        )
        self.assertEqual(holidays, sorted(str(d) for d in self.schedule["calendar"]["holidays"]))

    def test_every_minute_of_a_week_has_exactly_one_receiver(self):
        moment = at("2027-03-22T00:00")
        for _ in range(7 * 24 * 4 + 4):
            self.assertEqual(len(self.routing.notified(DOWN, moment)), 1, moment)
            moment += datetime.timedelta(minutes=15)

    def test_profiles_differ_only_in_receivers(self):
        prod = load("values-prod.yaml")["alertmanager"]["config"]
        # the only global setting of prod is the address of the Jira receiver
        self.assertEqual(set(prod), {"global", "receivers"})
        self.assertEqual(set(prod["global"]), {"jira_api_url"})
        names = [r["name"] for r in self.config["receivers"]]
        self.assertEqual(names, ["on-call", "jira"])
        self.assertEqual([r["name"] for r in prod["receivers"]], names)

    def test_local_uses_the_test_receiver_and_prod_reads_secrets_from_files(self):
        for receiver in self.config["receivers"]:
            (webhook,) = receiver["webhook_configs"]
            self.assertTrue(webhook["url"].startswith("http://alertmanager-test-receiver:8080/"), webhook)
        prod = load("values-prod.yaml")
        on_call, jira = prod["alertmanager"]["config"]["receivers"]
        self.assertIn("url_file", on_call["webhook_configs"][0])
        self.assertNotIn("url", on_call["webhook_configs"][0])
        self.assertNotIn("api_url", jira["jira_configs"][0])
        self.assertTrue(prod["alertmanager"]["config"]["global"]["jira_api_url"].startswith("https://"))
        auth = jira["jira_configs"][0]["http_config"]["basic_auth"]
        self.assertEqual(set(auth), {"username_file", "password_file"})
        self.assertFalse(prod["testReceiver"]["enabled"])


if __name__ == "__main__":
    sys.exit(unittest.main())
