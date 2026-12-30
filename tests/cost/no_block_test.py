#!/usr/bin/env python3
"""Exceeding the budget only notifies; chat keeps working (009 T011, FR-007).

Offline by default. AIP_LIVE=1 also needs a firing cost.budget_100, PROMETHEUS_URL, CHAT_URL,
CHAT_API_KEY and CHAT_MODEL, and sends one chat request.
"""

import json
import os
import pathlib
import re
import tempfile
import unittest
import urllib.parse
import urllib.request

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
# Anything that could act on a cost series or alert; platform/monitoring only shows and routes them.
CONSUMERS = ("apps", "serving", "platform", "clusters", "policies", "infra", "assistants", "images")
# The Datadog module only declares monitors that notify about cost.
EXEMPT = (("platform", "monitoring"), ("infra", "modules", "datadog"))
COST_NAME = re.compile(r"pool_cost:|\bcost\.(?:budget_\d+|forecast|deepseek_day|pool_off_schedule|pool_hourly)\b")
SUFFIXES = {".yaml", ".yml", ".json", ".go", ".py", ".sh", ".tf", ".hcl", ".tpl", ".js"}
NOTIFIERS = {"name", "webhook_configs", "jira_configs", "email_configs", "slack_configs"}
BUDGET_ALERTS = {"cost.budget_50", "cost.budget_80", "cost.budget_100"}


def consumers(root):
    """Files outside monitoring and Datadog that mention a cost series or alert."""
    found = []
    for top in CONSUMERS:
        for path in sorted((root / top).rglob("*")):
            relative = path.relative_to(root)
            if any(relative.parts[: len(e)] == e for e in EXEMPT) or path.suffix not in SUFFIXES:
                continue
            if path.is_file() and COST_NAME.search(path.read_text(encoding="utf-8", errors="ignore")):
                found.append(str(relative))
    return found


class NoBlockTest(unittest.TestCase):
    def test_budget_alerts_exist(self):
        path = ROOT / "observability" / "alerts" / "cost.yaml"
        self.assertTrue(path.is_file(), "no observability/alerts/cost.yaml")
        rules = [r for g in yaml.safe_load(path.read_text(encoding="utf-8"))["groups"] for r in g["rules"]]
        self.assertLessEqual(BUDGET_ALERTS, {r.get("alert") for r in rules})

    def test_nothing_acts_on_cost(self):
        self.assertEqual(consumers(ROOT), [])

    def test_a_consumer_is_detected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            (root / "apps" / "gateway").mkdir(parents=True)
            (root / "apps" / "gateway" / "limit.yaml").write_text("when: cost.budget_100\n")
            self.assertEqual(consumers(root), ["apps/gateway/limit.yaml"])

    def test_only_the_datadog_module_is_exempt_under_infra(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            for module in ("datadog", "other"):
                (root / "infra" / "modules" / module).mkdir(parents=True)
                (root / "infra" / "modules" / module / "main.tf").write_text('name = "cost.budget_100"\n')
            self.assertEqual(consumers(root), ["infra/modules/other/main.tf"])

    def test_receivers_only_notify(self):
        for name in ("values.yaml", "values-prod.yaml"):
            path = ROOT / "platform" / "monitoring" / "alertmanager" / name
            config = yaml.safe_load(path.read_text(encoding="utf-8"))["alertmanager"].get("config", {})
            for receiver in config.get("receivers", []):
                self.assertLessEqual(set(receiver), NOTIFIERS, name)
                for hook in receiver.get("webhook_configs", []):
                    self.assertNotRegex(hook.get("url", ""), "gateway|librechat|keda|models", name)


@unittest.skipUnless(os.environ.get("AIP_LIVE") == "1", "live check needs AIP_LIVE=1")
class LiveChatTest(unittest.TestCase):
    def test_chat_answers_over_budget(self):
        query = 'ALERTS{alertname="cost.budget_100",alertstate="firing"}'
        url = os.environ["PROMETHEUS_URL"] + "/api/v1/query?query=" + urllib.parse.quote(query)
        with urllib.request.urlopen(url, timeout=30) as response:
            self.assertTrue(json.load(response)["data"]["result"], "cost.budget_100 is not firing")
        body = {"model": os.environ["CHAT_MODEL"], "messages": [{"role": "user", "content": "ping"}], "max_tokens": 1}
        request = urllib.request.Request(
            os.environ["CHAT_URL"] + "/v1/chat/completions",
            data=json.dumps(body).encode(),
            headers={"Authorization": "Bearer " + os.environ["CHAT_API_KEY"], "Content-Type": "application/json"},
        )
        with urllib.request.urlopen(request, timeout=120) as response:
            self.assertEqual(response.status, 200)


if __name__ == "__main__":
    unittest.main()
