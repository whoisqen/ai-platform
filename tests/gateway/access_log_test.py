"""Offline check that the gateway access log holds no text a client can choose (004 T010)."""
import pathlib
import re
import unittest

import yaml

TEMPLATE = pathlib.Path(__file__).resolve().parents[2] / "apps" / "gateway" / "chart" / "templates" / "gateway.yaml"

# Envoy sets every one of these itself: no header, path, query, body or metadata.
ALLOWED = {
    "%START_TIME%", "%STREAM_ID%", "%ROUTE_NAME%", "%UPSTREAM_CLUSTER%", "%RESPONSE_CODE%",
    "%RESPONSE_FLAGS%", "%DURATION%", "%BYTES_RECEIVED%", "%BYTES_SENT%",
}


def envoy_proxy():
    doc = next(d for d in TEMPLATE.read_text().split("\n---\n") if re.search(r"(?m)^kind: EnvoyProxy$", d))
    # Helm lines are dropped: the telemetry block is static.
    return yaml.safe_load("\n".join(line for line in doc.splitlines() if "{{" not in line))


class AccessLogTest(unittest.TestCase):
    def setUp(self):
        self.settings = envoy_proxy()["spec"].get("telemetry", {}).get("accessLog", {}).get("settings", [])

    def test_one_setting_writes_json_to_stdout(self):
        # Without settings Envoy Gateway writes its default format, which has the path and client headers.
        self.assertEqual(len(self.settings), 1)
        self.assertEqual(self.settings[0]["format"]["type"], "JSON")
        self.assertEqual(self.settings[0]["sinks"], [{"type": "File", "file": {"path": "/dev/stdout"}}])
        self.assertEqual(set(self.settings[0]), {"format", "sinks"})

    def test_fields_are_only_values_set_by_envoy(self):
        fields = self.settings[0]["format"]["json"] if self.settings else {}
        self.assertTrue(fields)
        self.assertLessEqual(set(fields.values()), ALLOWED)
        for needed in ("%START_TIME%", "%ROUTE_NAME%", "%RESPONSE_CODE%", "%DURATION%"):
            self.assertIn(needed, fields.values())


if __name__ == "__main__":
    unittest.main()
