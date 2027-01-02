#!/usr/bin/env python3
"""Compares the replicas of a running platform with serving/schedule.yaml at the current time; see README.md."""

import datetime
import json
import os
import pathlib
import sys
import time
import urllib.parse
import urllib.request
import zoneinfo

import yaml

REPO = pathlib.Path(__file__).resolve().parents[2]
# a replica that the schedule has just started is allowed this long to become ready (006 SC-006)
WARMUP = datetime.timedelta(minutes=30)


def floors(schedule, now):
    """The minimum replicas of each pool at a local time."""
    calendar = schedule["calendar"]
    day = now.date().isoformat()
    if not calendar["from"] <= day <= calendar["to"]:
        raise SystemExit(f"FAIL: {day} is outside the calendar of serving/schedule.yaml")
    workday = now.strftime("%a").lower() in schedule["workdays"] and day not in calendar["holidays"]
    clock = now.strftime("%H:%M")
    result = {}
    for pool, rule in schedule["pools"].items():
        floor = rule.get("always", 0)
        if workday and clock < schedule["dayEnd"]:
            started = [step["replicas"] for step in rule.get("starts", []) if step["at"] <= clock]
            floor = max([floor, *started[-1:]])
        result[pool] = floor
    return result


def deployments():
    """Pool to Deployment name; a pool without a catalog entry has nothing to check."""
    entries = [yaml.safe_load(path.read_text()) for path in sorted((REPO / "serving/catalog/prod").glob("*.yaml"))]
    return {entry["pool"]: entry["name"] for entry in entries}


def value(metric, name):
    query = f'{metric}{{namespace="{os.environ.get("NAMESPACE", "models")}",deployment="{name}"}}'
    url = f"{os.environ['PROMETHEUS_URL'].rstrip('/')}/api/v1/query?query={urllib.parse.quote(query)}"
    try:
        with urllib.request.urlopen(url, timeout=30) as response:
            result = json.load(response)["data"]["result"]
        return int(float(result[0]["value"][1])) if len(result) == 1 else None
    except (OSError, ValueError, KeyError):
        return None


def sample(schedule, now):
    """Prints one line per pool and returns 0 as scheduled, 1 broken, 2 not verified."""
    wanted, before = floors(schedule, now), floors(schedule, now - WARMUP)
    status = 0
    for pool, name in deployments().items():
        floor, due = wanted[pool], min(wanted[pool], before[pool])
        spec = value("kube_deployment_spec_replicas", name)
        ready = value("kube_deployment_status_replicas_ready", name)
        if spec is None or ready is None:
            print(f"NOT VERIFIED {name}: no replica series")
            status = status or 2
            continue
        # with no floor the pool must be off, so run this without requests and night shifts
        ok = spec == 0 if floor == 0 else spec >= floor and ready >= due
        status = status if ok else 1
        expected = "off" if floor == 0 else f"at least {floor} wanted and {due} ready"
        print(f"{'PASS' if ok else 'FAIL'} {name} at {now:%a %H:%M}: {spec} wanted, {ready} ready; expected {expected}")
    return status


def main():
    if not os.environ.get("PROMETHEUS_URL"):
        print("FAIL: PROMETHEUS_URL is required, see tests/scaling/README.md", file=sys.stderr)
        return 64
    schedule = yaml.safe_load((REPO / "serving/schedule.yaml").read_text())["schedule"]
    zone = zoneinfo.ZoneInfo(schedule["timezone"])
    # NOW fixes the local start time for the offline test
    start = os.environ.get("NOW")
    start = datetime.datetime.fromisoformat(start) if start else datetime.datetime.now(zone).replace(tzinfo=None)
    duration, interval = float(os.environ.get("DURATION") or 0), float(os.environ.get("INTERVAL") or 60)
    began, statuses = time.monotonic(), set()
    while True:
        passed = time.monotonic() - began
        statuses.add(sample(schedule, start + datetime.timedelta(seconds=passed)))
        if passed >= duration:
            break
        time.sleep(interval)
    return 1 if 1 in statuses else max(statuses)


if __name__ == "__main__":
    sys.exit(main())
