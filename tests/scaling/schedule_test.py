#!/usr/bin/env python3
"""Checks serving/schedule.yaml, the KEDA schedule rendered from it and warm-up gating (006 T006-T009)."""

import copy
import datetime as dt
import functools
import http.server
import json
import pathlib
import re
import subprocess
import sys
import tempfile
import threading
import unittest
import zoneinfo

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
SCHEDULE_PATH = ROOT / "serving" / "schedule.yaml"
CATALOG_SCHEMA = ROOT / "serving" / "catalog" / "schema.json"
CHART = ROOT / "serving" / "chart"
PROD = ROOT / "serving" / "catalog" / "prod"
WARMUP = ROOT / "serving" / "warmup" / "warmup.py"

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


def helm(record, *overrides):
    """helm template of a prod record with the schedule file and autoscaling on."""
    with tempfile.TemporaryDirectory() as directory:
        args = ["helm", "template", "release", str(CHART), "--namespace", "models"]
        args += ["--values", str(PROD / f"{record}.yaml"), "--values", str(SCHEDULE_PATH)]
        for index, values in enumerate(({"autoscaling": {"enabled": True}}, *overrides)):
            path = pathlib.Path(directory) / f"{index}.yaml"
            path.write_text(yaml.safe_dump(values), encoding="utf-8")
            args += ["--values", str(path)]
        return subprocess.run(args, capture_output=True, encoding="utf-8", check=False)


@functools.cache
def scaled_object(record):
    result = helm(record)
    if result.returncode:
        raise AssertionError(result.stderr)
    (spec,) = [d["spec"] for d in yaml.safe_load_all(result.stdout) if d and d["kind"] == "ScaledObject"]
    return spec


def cron_triggers(spec):
    return [trigger["metadata"] for trigger in spec["triggers"] if trigger["type"] == "cron"]


def cron_window(metadata, day):
    """(start, end) of a cron trigger on a day, or None; only the syntax the chart emits."""
    start, end = metadata["start"].split(), metadata["end"].split()
    if start[2:] != end[2:]:
        raise AssertionError(f"start and end select different days: {metadata}")
    dom, month, dow = start[2:]
    if dom != "*" and dow != "*":
        raise AssertionError("cron would OR day of month and day of week")
    for field, value in ((dom, str(day.day)), (month, str(day.month)), (dow, WEEKDAYS[day.weekday()])):
        if field != "*" and value not in field.split(","):
            return None
    zone = zoneinfo.ZoneInfo(metadata["timezone"])
    first, last = (dt.datetime.combine(day, dt.time(int(f[1]), int(f[0])), zone) for f in (start, end))
    if first >= last:
        raise AssertionError(f"window ends before it starts: {metadata}")
    return first, last


def idle_replicas(spec, instant):
    """Replicas KEDA keeps without traffic: the floor, the open windows and the cooldown before zero."""
    local = instant.astimezone(KYIV)
    floor = spec["minReplicaCount"]
    windows = []
    for metadata in cron_triggers(spec):
        window = cron_window(metadata, local.date())
        if window:
            windows.append((*window, int(metadata["desiredReplicas"])))
    active = [count for first, last, count in windows if first <= local < last]
    if active:
        return max(floor, *active)
    cooldown = dt.timedelta(seconds=spec["cooldownPeriod"])
    if floor == 0 and any(last <= local < last + cooldown for _, last, _ in windows):
        return 1
    return floor


class KedaScheduleTest(unittest.TestCase):
    RECORDS = {"deepseek": "deepseek", "qwen-closed": "closed", "qwen-shared": "shared"}

    def test_every_day_follows_the_schedule(self):
        schedule = load_schedule()
        clocks = [(h, m) for hour in (7, 9, 17, 19) for h, m in ((hour, 0), (hour, 30), (hour - 1, 59), (hour, 29))]
        for record, pool in self.RECORDS.items():
            spec = scaled_object(record)
            day = CALENDAR_FIRST
            while day <= CALENDAR_LAST:
                for hour, minute in clocks:
                    instant = dt.datetime.combine(day, dt.time(hour, minute), KYIV)
                    expected = scheduled_replicas(schedule, pool, instant)
                    actual = idle_replicas(spec, instant)
                    if actual != expected:
                        self.fail(f"{record} {instant.isoformat()}: {actual} replicas, schedule says {expected}")
                day += dt.timedelta(days=1)

    def test_weekday_holidays_have_no_window(self):
        for record in ("deepseek", "qwen-closed"):
            for date in ("2027-01-01", "2027-03-08", "2027-06-28", "2027-07-15", "2027-08-24", "2027-10-01"):
                with self.subTest(f"{record} {date}"):
                    day = dt.date.fromisoformat(date)
                    self.assertEqual([cron_window(m, day) for m in cron_triggers(scaled_object(record))
                                      if cron_window(m, day)], [])

    def test_triggers_use_kyiv_time(self):
        zones = {m["timezone"] for m in cron_triggers(scaled_object("deepseek"))}
        self.assertEqual(zones, {"Europe/Kyiv"})

    def test_shared_pool_has_no_cron_trigger_and_never_stops(self):
        spec = scaled_object("qwen-shared")
        self.assertEqual(cron_triggers(spec), [])
        self.assertEqual(spec["minReplicaCount"], 1)

    def test_missing_series_do_not_hold_a_scheduled_model(self):
        # KEDA never scales to zero while a trigger errors, so an unscraped model would be billed all night
        for record in ("deepseek", "qwen-closed", "qwen-shared"):
            with self.subTest(record):
                spec = scaled_object(record)
                found = {t["metadata"]["ignoreNullValues"] for t in spec["triggers"] if t["type"] == "prometheus"}
                self.assertEqual(found, {"true" if cron_triggers(spec) else "false"})
                # an unreachable Prometheus is still an error, so the replica count is kept
                self.assertNotIn("fallback", spec)

    def test_limits_come_from_the_catalog(self):
        spec = scaled_object("deepseek")
        self.assertEqual((spec["minReplicaCount"], spec["maxReplicaCount"]), (0, 4))

    def test_canary_hold_keeps_one_replica_at_night(self):
        result = helm("deepseek", {"canaryHold": True})
        self.assertEqual(result.returncode, 0, result.stderr)
        (spec,) = [d["spec"] for d in yaml.safe_load_all(result.stdout) if d and d["kind"] == "ScaledObject"]
        self.assertEqual(spec["minReplicaCount"], 1)
        self.assertEqual(idle_replicas(spec, kyiv("2027-02-06", "03:00")), 1)

    def test_schedule_above_the_limit_fails_the_render(self):
        result = helm("deepseek", {"replicas": {"min": 0, "max": 1}})
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("replicas.max", result.stderr)


class FakeModel(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, status, body):
        self.send_response(status)
        self.end_headers()
        self.wfile.write(json.dumps(body).encode())

    def do_GET(self):
        self.reply(self.server.health, {})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.requests.append((self.path, body))
        chat = self.path == "/v1/chat/completions"
        status = self.server.chat_status if chat else self.server.status
        self.reply(status, {"usage": {"completion_tokens": self.server.tokens}})


class WarmupTrafficTest(unittest.TestCase):
    """A pod gets no traffic until the control request succeeds."""

    def warmup(self, health=200, status=200, tokens=3, chat_status=200, prompts=None):
        server = http.server.HTTPServer(("127.0.0.1", 0), FakeModel)
        server.health, server.status, server.tokens, server.requests = health, status, tokens, []
        server.chat_status = chat_status
        extra = [] if prompts is None else [json.dumps(prompts)]
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        try:
            url = f"http://127.0.0.1:{server.server_port}"
            result = subprocess.run([sys.executable, str(WARMUP), url, "deepseek", *extra],
                                    capture_output=True, encoding="utf-8", timeout=30, check=False)
        finally:
            server.shutdown()
            thread.join()
            server.server_close()
        return result, server.requests

    def test_control_request_for_the_served_model_passes(self):
        result, requests = self.warmup()
        self.assertEqual(result.returncode, 0, result.stderr)
        ((path, body),) = requests
        self.assertEqual((path, body["model"]), ("/v1/completions", "deepseek"))

    def test_failures_keep_the_pod_out_of_traffic(self):
        for name, fault in (("unhealthy", {"health": 503}), ("error", {"status": 500}), ("empty", {"tokens": 0})):
            with self.subTest(name):
                result, _ = self.warmup(**fault)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("warm-up:", result.stderr)

    def test_department_prompts_fill_the_cache_with_their_salt_and_mode(self):
        prompts = [{"system": "Answer for developers.", "cacheSalt": "developers", "chatTemplateKwargs": {"thinking": True}},
                   {"system": "Answer for support."}]
        result, requests = self.warmup(prompts=prompts)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([path for path, _ in requests], ["/v1/completions", "/v1/chat/completions", "/v1/chat/completions"])
        first, second = (body for _, body in requests[1:])
        self.assertEqual(first["messages"][0], {"role": "system", "content": "Answer for developers."})
        self.assertEqual((first["model"], first["cache_salt"]), ("deepseek", "developers"))
        self.assertEqual(first["chat_template_kwargs"], {"thinking": True})
        self.assertNotIn("cache_salt", second)
        self.assertNotIn("chat_template_kwargs", second)

    def test_a_failed_prompt_keeps_the_pod_out_of_traffic(self):
        result, _ = self.warmup(chat_status=400, prompts=[{"system": "Answer for support."}])
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("warm-up:", result.stderr)
        self.assertNotIn("Answer for support", result.stderr)

    def test_prompts_are_built_from_the_assistants_of_the_served_model(self):
        with tempfile.TemporaryDirectory() as folder:
            for department, model in (("hr", "qwen-closed"), ("development", "code"), ("support", "local-chat")):
                target = pathlib.Path(folder) / department
                target.mkdir()
                (target / "assistant.json").write_text(json.dumps({"model": model}), encoding="utf-8")
                (target / "instructions.md").write_text(f"Instructions of {department}.", encoding="utf-8")
            expected = {
                "deepseek": [{"system": "Instructions of development.", "cacheSalt": "developers",
                              "chatTemplateKwargs": {"thinking": True, "reasoning_effort": "high"}}],
                "qwen-closed": [{"system": "Instructions of hr.", "chatTemplateKwargs": {"enable_thinking": False}}],
                "qwen-shared": [],
            }
            for model, prompts in expected.items():
                result = subprocess.run([sys.executable, str(WARMUP.parent / "render.py"), model, folder],
                                        capture_output=True, encoding="utf-8", timeout=30, check=False)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(json.loads(result.stdout), {"warmupPrompts": prompts}, model)

    def test_startup_probe_passes_the_prompts_to_the_warmup(self):
        prompts = [{"system": "Answer for HR."}]
        result = helm("qwen-closed", {"warmupPrompts": prompts})
        self.assertEqual(result.returncode, 0, result.stderr)
        (deployment,) = [d for d in yaml.safe_load_all(result.stdout) if d and d["kind"] == "Deployment"]
        (container,) = deployment["spec"]["template"]["spec"]["containers"]
        self.assertEqual(json.loads(container["startupProbe"]["exec"]["command"][5]), prompts)

    def test_startup_probe_of_every_prod_model_runs_the_warmup(self):
        for record in ("deepseek", "qwen-closed", "qwen-shared"):
            with self.subTest(record):
                result = helm(record)
                self.assertEqual(result.returncode, 0, result.stderr)
                (deployment,) = [d for d in yaml.safe_load_all(result.stdout) if d and d["kind"] == "Deployment"]
                (container,) = deployment["spec"]["template"]["spec"]["containers"]
                command = container["startupProbe"]["exec"]["command"]
                self.assertEqual(command[:2], ["python3", "-c"])
                self.assertEqual(command[2].strip(), WARMUP.read_text(encoding="utf-8").strip())
                self.assertEqual(command[3:], ["http://127.0.0.1:8000", record])
                self.assertGreaterEqual(container["startupProbe"]["timeoutSeconds"], 300)

ASSISTANTS = ROOT / "assistants"
WARMUP_VALUES = WARMUP.parent / "prod"
METRICS = ROOT / "apps" / "gateway" / "metrics.yaml"


def prod_render(record):
    """The values files of a prod Application, in the order the chart expects them."""
    args = ["helm", "template", record, str(CHART), "--namespace", "models"]
    for path in (CHART / "values.yaml", PROD / f"{record}.yaml", SCHEDULE_PATH, METRICS,
                 CHART / "values-prod.yaml", WARMUP_VALUES / f"{record}.yaml"):
        args += ["--values", str(path)]
    result = subprocess.run(args, capture_output=True, encoding="utf-8", check=False)
    if result.returncode:
        raise AssertionError(result.stderr)
    return {d["kind"]: d for d in yaml.safe_load_all(result.stdout) if d}


class ProdValuesTest(unittest.TestCase):
    RECORDS = sorted(p.stem for p in PROD.glob("*.yaml"))

    def test_every_prod_model_scales_on_its_queue_and_schedule(self):
        pools = load_schedule()["pools"]
        for record in self.RECORDS:
            with self.subTest(record):
                spec = prod_render(record)["ScaledObject"]["spec"]
                queries = [t["metadata"].get("query", "") for t in spec["triggers"]]
                self.assertTrue(any("vllm:num_requests_waiting" in q for q in queries))
                pool = yaml.safe_load((PROD / f"{record}.yaml").read_text(encoding="utf-8"))["pool"]
                self.assertEqual(bool(cron_triggers(spec)), "starts" in pools[pool])

    def test_gateway_demand_wakes_deepseek(self):
        spec = prod_render("deepseek")["ScaledObject"]["spec"]
        demand = yaml.safe_load(METRICS.read_text(encoding="utf-8"))["demand"]["deepseek"]["query"]
        self.assertIn(demand, [t["metadata"].get("query") for t in spec["triggers"]])

    def test_warmup_values_match_the_assistants(self):
        self.assertEqual(sorted(p.stem for p in WARMUP_VALUES.glob("*.yaml")), self.RECORDS)
        for record in self.RECORDS:
            with self.subTest(record):
                result = subprocess.run(
                    [sys.executable, "-B", str(WARMUP.parent / "render.py"), "--by-group", record, str(ASSISTANTS)],
                    capture_output=True, encoding="utf-8", timeout=30, check=False)
                self.assertEqual(result.returncode, 0, result.stderr)
                committed = (WARMUP_VALUES / f"{record}.yaml").read_text(encoding="utf-8")
                self.assertEqual(committed, result.stdout)

    def test_prod_renders_warm_the_department_prompts(self):
        prompts = json.loads((WARMUP_VALUES / "qwen-shared.yaml").read_text(encoding="utf-8"))["warmupPrompts"]
        self.assertEqual(
            sorted(p["system"] for p in prompts),
            sorted((ASSISTANTS / d / "instructions.md").read_text(encoding="utf-8") for d in ("sales", "support")))
        (container,) = prod_render("qwen-shared")["Deployment"]["spec"]["template"]["spec"]["containers"]
        self.assertEqual(json.loads(container["startupProbe"]["exec"]["command"][5]), prompts)


if __name__ == "__main__":
    unittest.main()
