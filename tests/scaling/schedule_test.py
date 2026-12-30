#!/usr/bin/env python3
"""Checks serving/schedule.yaml: hours, holidays and daylight saving time (006 T006, T007)."""

import copy
import datetime as dt
import json
import pathlib
import re
import unittest
import zoneinfo

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
SCHEDULE_PATH = ROOT / "serving" / "schedule.yaml"
CATALOG_SCHEMA = ROOT / "serving" / "catalog" / "schema.json"

KYIV = zoneinfo.ZoneInfo("Europe/Kyiv")
WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
TIME = re.compile(r"([01]\d|2[0-3]):[0-5]\d")

# Expectations are written here separately from the YAML so that the check does not repeat the file.
CALENDAR_FIRST = dt.date(2026, 12, 28)
CALENDAR_LAST = dt.date(2027, 12, 31)
# Assumption: holidays from article 73 of the Labour Code, Easter and Trinity Sundays by Orthodox reckoning.
HOLIDAYS = {
    dt.date(2027, month, day)
    for month, day in (
        (1, 1), (3, 8), (5, 1), (5, 2), (5, 8), (6, 20),
        (6, 28), (7, 15), (8, 24), (10, 1), (12, 25),
    )
}


def load_schedule():
    return yaml.safe_load(SCHEDULE_PATH.read_text(encoding="utf-8"))["schedule"]


def parse_date(value):
    if not isinstance(value, str):
        raise ValueError(f"date must be a quoted string: {value!r}")
    return dt.date.fromisoformat(value)


def parse_time(value):
    if not isinstance(value, str) or not TIME.fullmatch(value):
        raise ValueError(f"time must be a quoted HH:MM string: {value!r}")
    return dt.time.fromisoformat(value)


def validate(schedule):
    """Raises ValueError if the schedule is written incorrectly."""
    pools = json.loads(CATALOG_SCHEMA.read_text(encoding="utf-8"))["properties"]["pool"]["enum"]
    if set(schedule["pools"]) != set(pools):
        raise ValueError(f"pools must match the catalog: {sorted(pools)}")
    if not set(schedule["workdays"]) <= set(WEEKDAYS):
        raise ValueError("unknown weekday")
    end = parse_time(schedule["dayEnd"])
    for name, pool in schedule["pools"].items():
        times = [parse_time(step["at"]) for step in pool.get("starts", [])]
        if times != sorted(set(times)) or any(at >= end for at in times):
            raise ValueError(f"{name}: starts must be ascending and before the end of the day")
    first = parse_date(schedule["calendar"]["from"])
    last = parse_date(schedule["calendar"]["to"])
    days = [parse_date(value) for value in schedule["calendar"]["holidays"]]
    if days != sorted(set(days)):
        raise ValueError("holidays must be ascending without duplicates")
    if any(not first <= day <= last for day in days):
        raise ValueError("holiday outside the calendar")


def scheduled_replicas(schedule, pool, instant):
    """Minimum pool replicas by schedule at instant (timezone aware)."""
    local = instant.astimezone(zoneinfo.ZoneInfo(schedule["timezone"]))
    calendar = schedule["calendar"]
    if not parse_date(calendar["from"]) <= local.date() <= parse_date(calendar["to"]):
        raise ValueError(f"calendar does not cover {local.date()}")
    entry = schedule["pools"][pool]
    replicas = entry.get("always", 0)
    working = (
        WEEKDAYS[local.weekday()] in schedule["workdays"]
        and local.date().isoformat() not in calendar["holidays"]
    )
    if working and local.time() < parse_time(schedule["dayEnd"]):
        # the latest passed step wins, so a later step can scale down to `always` but not below
        passed = [step["replicas"] for step in entry.get("starts", []) if local.time() >= parse_time(step["at"])]
        if passed:
            replicas = max(replicas, passed[-1])
    return replicas


def kyiv(date, clock):
    return dt.datetime.combine(dt.date.fromisoformat(date), dt.time.fromisoformat(clock), KYIV)


def utc(text):
    return dt.datetime.fromisoformat(text).replace(tzinfo=dt.timezone.utc)


class ScheduleTest(unittest.TestCase):
    def setUp(self):
        self.schedule = load_schedule()

    def assert_replicas(self, instant, deepseek, closed, code, shared=1):
        expected = {"deepseek": deepseek, "closed": closed, "code": code, "shared": shared}
        actual = {pool: scheduled_replicas(self.schedule, pool, instant) for pool in expected}
        self.assertEqual(actual, expected, instant.isoformat())

    def test_file_is_valid_and_uses_kyiv_time(self):
        validate(self.schedule)
        self.assertEqual(self.schedule["timezone"], "Europe/Kyiv")
        self.assertEqual(self.schedule["workdays"], ["mon", "tue", "wed", "thu", "fri"])

    def test_workday_start_order(self):
        for clock, deepseek, others in (
            ("06:59", 0, 0),
            ("07:00", 1, 0),
            ("07:29", 1, 0),
            ("07:30", 1, 1),
            ("08:00", 1, 1),
            ("09:29", 1, 1),
            ("09:30", 2, 1),
            ("10:00", 2, 1),
            ("16:59", 2, 1),
            ("17:00", 1, 1),
        ):
            with self.subTest(clock):
                self.assert_replicas(kyiv("2027-02-02", clock), deepseek, others, others)

    def test_day_end(self):
        # assumption: the day ends at 19:00, the specification does not say
        self.assert_replicas(kyiv("2027-02-02", "18:59"), 1, 1, 1)
        self.assert_replicas(kyiv("2027-02-02", "19:00"), 0, 0, 0)
        self.assert_replicas(kyiv("2027-02-02", "23:30"), 0, 0, 0)

    def test_weekend_and_holiday_keep_only_shared(self):
        for date in ("2027-02-06", "2027-02-07", "2027-03-08", "2027-07-15"):
            for clock in ("03:00", "07:00", "07:30", "09:30", "12:00", "17:00"):
                with self.subTest(f"{date} {clock}"):
                    self.assert_replicas(kyiv(date, clock), 0, 0, 0)

    def test_daylight_saving_keeps_local_start(self):
        # the 2027 transitions fall on Sundays, 28 March and 31 October
        for before, at in (
            ("2027-03-26T04:59", "2027-03-26T05:00"),
            ("2027-03-29T03:59", "2027-03-29T04:00"),
            ("2027-10-29T03:59", "2027-10-29T04:00"),
            ("2027-11-01T04:59", "2027-11-01T05:00"),
        ):
            with self.subTest(at):
                self.assert_replicas(utc(before), 0, 0, 0)
                self.assert_replicas(utc(at), 1, 0, 0)

    def test_every_day_of_the_year_ahead(self):
        self.assertGreaterEqual((CALENDAR_LAST - CALENDAR_FIRST).days, 365)
        day = CALENDAR_FIRST
        while day <= CALENDAR_LAST:
            working = day.weekday() < 5 and day not in HOLIDAYS
            with self.subTest(day.isoformat()):
                date = day.isoformat()
                self.assert_replicas(kyiv(date, "07:00"), int(working), 0, 0)
                self.assert_replicas(kyiv(date, "07:30"), int(working), int(working), int(working))
                self.assert_replicas(kyiv(date, "09:30"), 2 * working, int(working), int(working))
                self.assert_replicas(kyiv(date, "17:00"), int(working), int(working), int(working))
            day += dt.timedelta(days=1)

    def test_date_outside_calendar_is_an_error(self):
        for date in ("2026-12-27", "2028-01-01"):
            with self.subTest(date), self.assertRaises(ValueError):
                scheduled_replicas(self.schedule, "deepseek", kyiv(date, "12:00"))

    def test_broken_schedules_are_rejected(self):
        cases = {
            "duplicate holiday": lambda s: s["calendar"]["holidays"].append("2027-12-25"),
            "impossible date": lambda s: s["calendar"]["holidays"].append("2027-02-30"),
            "unquoted date": lambda s: s["calendar"]["holidays"].append(dt.date(2027, 12, 31)),
            "holiday out of range": lambda s: s["calendar"]["holidays"].append("2028-01-01"),
            "unknown pool": lambda s: s["pools"].update(gpu={"always": 1}),
            "unquoted time": lambda s: s.update(dayEnd=1140),
            "start after day end": lambda s: s["pools"]["code"]["starts"][0].update(at="20:00"),
        }
        for name, damage in cases.items():
            broken = copy.deepcopy(self.schedule)
            damage(broken)
            with self.subTest(name), self.assertRaises(ValueError):
                validate(broken)


class WarmupTrafficTest(unittest.TestCase):
    @unittest.skip("not run: requires 006 T008, T009 and a cluster")
    def test_no_traffic_before_warmup(self):
        self.fail("the check that blocks traffic before warm-up is not written yet")


if __name__ == "__main__":
    unittest.main()
