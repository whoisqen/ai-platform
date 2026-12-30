#!/usr/bin/env python3
"""Перевіряє формат serving/prices.yaml: джерела, ціни платформ і пули."""

import copy
import datetime
import re
import unittest
import urllib.parse

import yaml

from catalog_test import CATALOG, SCHEMA, load

PRICES = CATALOG.parent / "prices.yaml"
POOLS = set(SCHEMA["properties"]["pool"]["enum"])


def is_price(value):
    return type(value) in (int, float) and value > 0


def is_official(url):
    parsed = urllib.parse.urlparse(str(url))
    host = parsed.hostname or ""
    return parsed.scheme == "https" and (host == "nebius.com" or host.endswith(".nebius.com"))


def is_past_date(value):
    try:
        return datetime.date.fromisoformat(value) <= datetime.date.today()
    except (TypeError, ValueError):
        return False


def check(data):
    """Повертає порушення формату цін."""
    found = []
    if data.get("currency") != "USD" or data.get("unit") != "gpu-hour":
        found.append("currency або unit")
    if data.get("taxesIncluded") is not False:
        found.append("taxesIncluded")
    if not is_past_date(data.get("checked")):
        found.append("checked")
    sources = data.get("sources")
    if not sources or not all(is_official(url) for url in sources):
        found.append("sources")
    platforms = data.get("platforms") or {}
    for name, platform in platforms.items():
        if not platform.get("regions"):
            found.append(f"{name}: regions")
        if not is_price(platform.get("onDemand")):
            found.append(f"{name}: onDemand")
        preemptible = platform.get("preemptible") or {}
        # current: null означає невідому ціну, пропуск ключа не дозволено
        if "current" not in preemptible or not (preemptible["current"] is None or is_price(preemptible["current"])):
            found.append(f"{name}: preemptible.current")
        if not is_price(preemptible.get("from")):
            found.append(f"{name}: preemptible.from")
    if data.get("platform") not in platforms:
        found.append("platform")
    elif data.get("region") not in platforms[data["platform"]].get("regions", []):
        found.append("region")
    pools = data.get("pools") or {}
    if set(pools) != POOLS:
        found.append("pools")
    for name, pool in pools.items():
        # a pool may run on its own platform and region, as DeepSeek does on H200
        platform = platforms.get(pool.get("platform", data.get("platform")), {})
        if ("platform" in pool or "region" in pool) and pool.get("region") not in platform.get("regions", []):
            found.append(f"{name}: region")
        preset = re.match(r"(\d+)gpu-\d+vcpu-\d+gb$", str(pool.get("preset")))
        if not preset or type(pool.get("gpus")) is not int or pool["gpus"] != int(preset[1]):
            found.append(f"{name}: gpus або preset")
        elif pool["preset"] not in platform.get("presets", []):
            found.append(f"{name}: preset не з платформи")
    return found


class PricesTest(unittest.TestCase):
    def setUp(self):
        self.data = load(PRICES)

    def test_prices_match_format(self):
        self.assertEqual(check(self.data), [])

    def test_broken_prices_are_rejected(self):
        platform = self.data["platform"]
        cases = [
            (("currency",), "EUR", "currency або unit"),
            (("checked",), "2999-01-01", "checked"),
            (("sources",), ["https://example.com/nebius.com"], "sources"),
            (("platforms", platform, "onDemand"), True, f"{platform}: onDemand"),
            (("platforms", platform, "preemptible"), {"from": 1}, f"{platform}: preemptible.current"),
            (("region",), "us-central1", "region"),
            (("pools", "deepseek", "gpus"), 1, "deepseek: gpus або preset"),
        ]
        for path, value, expected in cases:
            with self.subTest(expected=expected):
                data = copy.deepcopy(self.data)
                target = data
                for key in path[:-1]:
                    target = target[key]
                target[path[-1]] = value
                self.assertEqual(check(data), [expected])

    def test_presets_of_another_platform_are_rejected(self):
        self.data.update(platform="gpu-h200-sxm", region="eu-north1")
        expected = [f"{name}: preset не з платформи" for name in self.data["pools"] if name != "deepseek"]
        self.assertEqual(check(self.data), expected)

    def test_deepseek_runs_on_h200(self):
        pool = self.data["pools"]["deepseek"]
        self.assertEqual(
            (pool["platform"], pool["preset"], pool["gpus"]), ("gpu-h200-sxm", "8gpu-128vcpu-1600gb", 8)
        )
        self.assertIn(pool["region"], ("eu-north1", "eu-west1"))

    def test_missing_pool_is_rejected(self):
        del self.data["pools"]["code"]
        self.assertEqual(check(self.data), ["pools"])


if __name__ == "__main__":
    unittest.main()
