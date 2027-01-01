#!/usr/bin/env python3
"""Requests of a switched-off pool go to qwen-shared with a separate cache (006 T014, US2.6); render checks need helm."""

import pathlib
import shutil
import unittest

import yaml

import render as gateway

GATEWAY = gateway.REPO / "apps" / "gateway"


def load(name):
    return yaml.safe_load((GATEWAY / name).read_text(encoding="utf-8"))


class NightRoutesFileTest(unittest.TestCase):
    def test_the_closed_pool_is_replaced_by_the_shared_one(self):
        night = load("night-routes.yaml")
        self.assertEqual((night["models"], night["backend"]), (["qwen-closed"], "qwen-shared"))
        self.assertFalse(set(night["models"]) & set(load("fallback.yaml")["models"]))
        self.assertIn(night["backend"], load("routes.yaml")["departments"]["backends"])

    def test_the_chart_reads_the_file(self):
        link = gateway.CHART / "night-routes.yaml"
        self.assertEqual(link.resolve(), pathlib.Path(GATEWAY / "night-routes.yaml"))


@unittest.skipUnless(shutil.which("helm"), "helm is not on PATH")
class NightRoutesRenderTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.docs = gateway.render()

    def test_closed_pool_first_and_shared_only_when_it_is_not_ready(self):
        for headers in ({}, {"x-reasoning": "on"}):
            own = gateway.upstream(self.docs, "qwen-closed", headers, {"cache_salt": "developers"})
            other = gateway.upstream(self.docs, "qwen-closed", headers, {"cache_salt": "developers"}, attempt=1)
            self.assertEqual((own[0], other[0]), ("qwen-closed", "qwen-shared"))
            self.assertEqual(other[1]["chat_template_kwargs"], own[1]["chat_template_kwargs"])

    def test_each_closed_department_keeps_its_salt_on_the_shared_pool(self):
        for department in ["hr", "accounting", "management"]:
            headers = gateway.department_headers([department])
            for attempt in [0, 1]:
                _, body = gateway.upstream(self.docs, "qwen-closed", headers, attempt=attempt)
                self.assertEqual(body["cache_salt"], department, attempt)


if __name__ == "__main__":
    unittest.main()
