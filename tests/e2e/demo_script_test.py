#!/usr/bin/env python3
"""Runs tests/e2e/demo_test.sh against stub kubectl, curl and docker; no cluster is needed."""

import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest

REPO = pathlib.Path(__file__).resolve().parents[2]
SCRIPT = REPO / "tests" / "e2e" / "demo_test.sh"
# The stub plays the cluster: load is on after the first load request and off once the script stops it.
STUB = '''#!{python}
import json, os, pathlib, sys

name = pathlib.Path(sys.argv[0]).name
line = " ".join(sys.argv[1:])
work = pathlib.Path(os.environ["STUB_DIR"])
repo = pathlib.Path(os.environ["STUB_REPO"])
mode = os.environ["MODE"]
loaded = (work / "loaded").exists()
stopped = any(repo.glob(".local/demo-test.*/stop"))
busy = loaded and not stopped
if name == "docker":
    print("127.0.0.1:18443")
elif name == "curl":
    body = json.loads(sys.argv[sys.argv.index("-d") + 1])
    if body["max_tokens"] == 16:
        (work / "loaded").touch()
    print(json.dumps({{"model": body["model"], "choices": [{{"message": {{"content": "hello"}}}}]}}))
elif line == "config current-context":
    print("admin@ai-platform-local")
elif "get application" in line:
    print("Synced/Healthy", end="")
elif "get secret" in line:
    print("Y2E=", end="")
elif "scale deployment/example" in line:
    pass
elif "get deployment" in line:
    print(2 if "local-simulator" in line and busy and mode != "no-scaling" else 1, end="")
elif "api/v1/alerts" in line:
    firing = (busy and mode != "no-alert") or (stopped and mode == "stuck-alert")
    alerts = [{{"labels": {{"alertname": "model.waiting"}}, "state": "firing"}}] if firing else []
    print(json.dumps({{"data": {{"alerts": alerts}}}}))
else:
    sys.exit(f"unexpected {{name}} {{line}}")
'''


class DemoScriptTest(unittest.TestCase):
    def run_demo(self, mode):
        with tempfile.TemporaryDirectory(prefix="demo-script-") as temporary:
            work = pathlib.Path(temporary)
            repo, stubs = work / "repo", work / "bin"
            for directory in (repo / "tests/e2e", repo / "clusters/local/apps", repo / ".local/ai-platform-local", stubs):
                directory.mkdir(parents=True)
            shutil.copy(SCRIPT, repo / "tests/e2e/demo_test.sh")
            (repo / "clusters/local/apps/example.yaml").write_text("", encoding="utf-8")
            (repo / ".local/ai-platform-local/kubeconfig").write_text("stub", encoding="utf-8")
            for name in ("kubectl", "curl", "docker"):
                (stubs / name).write_text(STUB.format(python=sys.executable), encoding="utf-8")
                (stubs / name).chmod(0o755)
            (stubs / "sleep").write_text("#!/bin/sh\nexec /bin/sleep 0.1\n", encoding="utf-8")
            (stubs / "sleep").chmod(0o755)
            env = {**os.environ, "PATH": f"{stubs}:{os.environ['PATH']}", "MODE": mode, "STUB_DIR": str(work),
                   "STUB_REPO": str(repo), "DEMO_LOAD_WORKERS": "1", "DEMO_TIMEOUT": "3"}
            env.pop("AIP_CLUSTER", None)
            env.pop("AIP_DIR", None)
            return subprocess.run(["bash", str(repo / "tests/e2e/demo_test.sh")], env=env, capture_output=True,
                                  encoding="utf-8", check=False, timeout=60)

    def test_scales_out_under_load_and_back(self):
        result = self.run_demo("ok")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        expected = ["local-simulator: 2 replicas available under load", "alert model.waiting: firing",
                    "alert model.waiting: resolved", "local-simulator: back to 1 replica", "PASS: local demo"]
        positions = [result.stdout.find(text) for text in expected]
        self.assertNotIn(-1, positions, result.stdout)
        self.assertEqual(positions, sorted(positions))

    def assert_fails(self, mode, message):
        result = self.run_demo(mode)
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn(message, result.stderr)
        self.assertNotIn("PASS: local demo", result.stdout)

    def test_no_scale_out_fails(self):
        self.assert_fails("no-scaling", "was not scaled above 1 replica")

    def test_a_silent_alert_fails(self):
        self.assert_fails("no-alert", "the queue alert did not fire")

    def test_an_alert_that_stays_fails(self):
        self.assert_fails("stuck-alert", "the queue alert did not resolve")


if __name__ == "__main__":
    unittest.main()
