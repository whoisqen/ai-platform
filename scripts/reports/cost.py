#!/usr/bin/env python3
"""GPU cost by pool and Kyiv day from the hours the pools ran (009 T012).

Hours are desired replicas from Prometheus; a replica is one server of its pool, priced by serving/prices.yaml.
Disks, CPU nodes, network, storage, drain and empty-node delay are not included.
Prometheus keeps 24 hours, so one run cannot rebuild a month.
"""

import argparse
import json
import pathlib
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import yaml

PRICES = pathlib.Path(__file__).resolve().parents[2] / "serving" / "prices.yaml"
QUERY = 'kube_deployment_spec_replicas{namespace="models"}'
KYIV = ZoneInfo("Europe/Kyiv")
# assumption: Deployment names are the catalog model names, a canary release adds a suffix
POOLS = {"deepseek": "deepseek", "qwen-shared": "shared", "qwen-closed": "closed", "qwen-code": "code"}
MODEL = re.compile(rf"({'|'.join(POOLS)})(-.+)?")


class ReportError(Exception):
    pass


def load_prices(path=PRICES):
    return yaml.safe_load(pathlib.Path(path).read_text(encoding="utf-8"))


def rates(prices):
    """Price of one server of each pool in USD per hour."""
    return {
        name: pool["gpus"] * prices["platforms"][pool.get("platform", prices["platform"])]["onDemand"]
        for name, pool in prices["pools"].items()
    }


def report(data, rate, step):
    """Turns a query_range response into hours and cost by day and pool."""
    if data.get("status") != "success":
        raise ReportError(f"Prometheus error: {data.get('error', 'unknown')}")
    seconds, covered, last = {}, {}, 0
    for item in data["data"]["result"]:
        model = MODEL.fullmatch(item["metric"].get("deployment", ""))
        if not model:
            continue
        for timestamp, value in item["values"]:
            day = datetime.fromtimestamp(float(timestamp), KYIV).date().isoformat()
            key = (day, POOLS[model.group(1)])
            seconds[key] = seconds.get(key, 0) + float(value) * step
            covered.setdefault(day, set()).add(timestamp)
            last = max(last, float(timestamp))
    if not seconds:
        raise ReportError("no replica samples of model Deployments in the response")
    rows = [
        {"day": day, "pool": pool, "hours": round(total / 3600, 2), "price": round(rate[pool], 2),
         "usd": round(total / 3600 * rate[pool], 2)}
        for (day, pool), total in sorted(seconds.items())
    ]
    return {
        "rows": rows,
        "total_usd": round(sum(total / 3600 * rate[pool] for (_, pool), total in seconds.items()), 2),
        # hours with samples; missing hours are unknown, not free
        "covered_hours": {day: round(len(stamps) * step / 3600, 2) for day, stamps in sorted(covered.items())},
        "updated": datetime.fromtimestamp(last, KYIV).isoformat(),
    }


def fetch(base, since, until, step):
    query = urllib.parse.urlencode({"query": QUERY, "start": since.timestamp(), "end": until.timestamp(), "step": step})
    with urllib.request.urlopen(f"{base.rstrip('/')}/api/v1/query_range?{query}", timeout=30) as response:
        return json.load(response)


def parse_arguments(argv):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--prometheus", help="base URL of Prometheus")
    source.add_argument("--input", help="recorded query_range response")
    parser.add_argument("--hours", type=int, default=24, help="window that ends now")
    parser.add_argument("--step", type=int, default=60, help="sample step in seconds")
    return parser.parse_args(argv)


def main(argv=None):
    args = parse_arguments(argv)
    try:
        if args.input:
            data = json.loads(pathlib.Path(args.input).read_text(encoding="utf-8"))
        else:
            until = datetime.now(timezone.utc)
            # query_range includes both ends, so the window starts one step late
            since = until - timedelta(hours=args.hours) + timedelta(seconds=args.step)
            data = fetch(args.prometheus, since, until, args.step)
        result = report(data, rates(load_prices()), args.step)
    except (ReportError, OSError, ValueError, urllib.error.URLError) as error:
        print(f"cost: {error}", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
