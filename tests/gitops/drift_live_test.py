#!/usr/bin/env python3
"""Runs tests/gitops/drift_live.sh against a stub kubectl; no cluster is needed."""

import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest

REPO = pathlib.Path(__file__).resolve().parents[2]
PAUSE = "autoscaling.keda.sh/paused-replicas"
# The stub plays Argo CD and KEDA; MODE breaks one of them.
KUBECTL = '''#!{python}
import json, os, pathlib, sys

path = pathlib.Path(os.environ["STUB_STATE"])
state = json.loads(path.read_text())
args = sys.argv[1:]
mode = os.environ["MODE"]
line = " ".join(args)
state["calls"].append(line)
if line == "config current-context":
    print("admin@ai-platform-local")
elif "get application" in line:
    if "annotations" in line:
        print("", end="")
    elif "sync.status}}/" in line:
        print("Synced/Healthy", end="")
    else:
        print("OutOfSync" if mode == "out-of-sync" and state["paused"] else "Synced", end="")
elif "get deployment" in line:
    name = args[args.index("deployment") + 1]
    print(state[name], end="")
    # self-heal puts the replicas from Git back after the first look
    if mode == "self-heal" and name == "local-simulator" and state["paused"]:
        state[name] = 1
elif "scale deployment/example" in line:
    state["example"] = 1
elif "annotate scaledobject" in line:
    value = args[-1] if args[-1] != "--overwrite" else args[-2]
    if value.endswith("-"):
        state["paused"] = False
        state["local-simulator"] = 1
    else:
        state["paused"] = True
        if mode != "no-keda":
            state["local-simulator"] = int(value.split("=")[1])
path.write_text(json.dumps(state))
'''


class DriftLiveTest(unittest.TestCase):
    def run_live(self, mode):
        with tempfile.TemporaryDirectory(prefix="drift-live-") as temporary:
            work = pathlib.Path(temporary)
            kubectl = work / "kubectl"
            kubectl.write_text(KUBECTL.format(python=sys.executable), encoding="utf-8")
            kubectl.chmod(0o755)
            state = work / "state.json"
            state.write_text(json.dumps({"example": 1, "local-simulator": 1, "paused": False, "calls": []}))
            env = {**os.environ, "PATH": f"{work}:{os.environ['PATH']}", "STUB_STATE": str(state), "MODE": mode,
                   "KUBECONFIG": str(work / "kubeconfig"), "AIP_WAIT_SECONDS": "1", "AIP_HOLD_SECONDS": "1",
                   "AIP_POLL_SECONDS": "0.1"}
            result = subprocess.run(["bash", str(REPO / "tests/gitops/drift_live.sh")], env=env, capture_output=True,
                                    encoding="utf-8", check=False, timeout=60)
            return result, json.loads(state.read_text())

    def assert_autoscaler_released(self, state):
        self.assertIn(f"-n models annotate scaledobject local-simulator {PAUSE}-", state["calls"])
        self.assertFalse(state["paused"])

    def test_a_change_of_the_autoscaler_is_not_drift(self):
        result, state = self.run_live("ok")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"-n models annotate scaledobject local-simulator {PAUSE}=2 --overwrite", state["calls"])
        self.assert_autoscaler_released(state)

    def test_self_heal_of_the_autoscaled_replicas_fails(self):
        result, state = self.run_live("self-heal")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("reverted the replicas of the autoscaler", result.stderr)
        self.assert_autoscaler_released(state)

    def test_out_of_sync_application_fails(self):
        result, state = self.run_live("out-of-sync")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("OutOfSync", result.stderr)
        self.assert_autoscaler_released(state)

    def test_an_autoscaler_that_does_not_scale_fails(self):
        result, state = self.run_live("no-keda")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("KEDA did not scale", result.stderr)
        self.assert_autoscaler_released(state)


if __name__ == "__main__":
    unittest.main()
