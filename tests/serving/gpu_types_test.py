"""Checks serving/catalog/gpu-types.yaml and that the prod catalog fits H200 cards (009 SC-005)."""

import pathlib
import unittest

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
SERVING = ROOT / "serving"
H200 = "gpu-h200-sxm"


def load(path):
    return yaml.safe_load(path.read_text(encoding="utf-8"))


class GpuTypesTest(unittest.TestCase):
    def setUp(self):
        path = SERVING / "catalog" / "gpu-types.yaml"
        self.assertTrue(path.is_file(), "serving/catalog/gpu-types.yaml is missing")
        self.cards = {name: entry["cardMemoryGiB"] for name, entry in load(path)["platforms"].items()}
        self.prices = load(SERVING / "prices.yaml")
        self.records = {p.stem: load(p) for p in sorted((SERVING / "catalog" / "prod").glob("*.yaml"))}

    def test_every_priced_platform_has_card_memory(self):
        self.assertEqual(set(self.cards), set(self.prices["platforms"]))
        for memory in self.cards.values():
            self.assertGreater(memory, 0)

    def test_chart_default_is_the_card_of_the_prod_platform(self):
        chart = load(SERVING / "chart" / "values.yaml")
        self.assertEqual(chart["cardMemoryGiB"], self.cards[self.prices["platform"]])

    def test_records_that_name_a_card_match_their_pool(self):
        named = {name: r for name, r in self.records.items() if "cardMemoryGiB" in r}
        self.assertTrue(named)
        for name, record in named.items():
            platform = self.prices["pools"][record["pool"]].get("platform", self.prices["platform"])
            self.assertEqual(record["cardMemoryGiB"], self.cards[platform], name)

    def test_prod_catalog_fits_h200_cards(self):
        h200 = self.cards[H200]
        with_gpu = {name: r for name, r in self.records.items() if "gpu" in r}
        self.assertTrue(with_gpu)
        for name, record in with_gpu.items():
            self.assertLessEqual(record["gpu"]["memoryGiB"], h200, name)
        # models of the time-sliced pool share one card
        shared = sum(r["gpu"]["memoryGiB"] for r in with_gpu.values() if r["pool"] == "shared")
        self.assertLessEqual(shared, h200)


if __name__ == "__main__":
    unittest.main()
