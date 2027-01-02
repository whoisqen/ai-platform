#!/usr/bin/env python3
"""Runs tests/scaling/nodes_live.sh against a stub kubectl with a simulated clock; no cluster is needed."""

import os
import pathlib
import subprocess
import sys
import tempfile
import unittest

SCRIPT = pathlib.Path(__file__).resolve().parent / "nodes_live.sh"
# The script sleeps in its own shell, so a shell function can move its clock forward.
CLOCK = 'sleep() { SECONDS=$((SECONDS + $1)); echo "$1" >>"$STUB_DIR/clock"; }\n'
STUB = '''#!{python}
import json, os, pathlib, re, sys

args = sys.argv[1:]
line = " ".join(args)
work = pathlib.Path(os.environ["STUB_DIR"])
mode = os.environ["MODE"]
clock = work / "clock"
now = sum(int(x) for x in clock.read_text().split()) if clock.exists() else 0
state_file = work / "state"
state = json.loads(state_file.read_text()) if state_file.exists() else {{}}


def since(event, seconds):
    return event in state and now - state[event] >= seconds


def nodes(group):
    removal = 60 if mode == "early-removal" else 600
    removed = mode != "never-removed" and since("deleted", removal)
    fallback = mode != "no-fallback" and since("second", 60 if mode == "early-fallback" else 300)
    if group == "shared-preemptible":
        return "first" in state and mode != "no-scale-up" and not removed
    if group == "shared":
        return mode == "regular-first" and "first" in state
    if group == "fallback-preemptible":
        return "second" in state and (not fallback or mode == "failed-server-stays")
    return fallback and not removed


if line == "config current-context":
    print("admin@ai-platform-local")
elif args[:2] in (["create", "namespace"], ["delete", "namespace"]):
    pass
elif args[:2] == ["get", "nodes"]:
    group = args[3].split("=")[1]
    if nodes(group):
        print("node/" + group + "-0")
elif "apply" in args:
    state[re.search(r"name: (\\w+)", sys.stdin.read()).group(1)] = now
elif "get pod" in line:
    group = "shared-preemptible" if "get pod first" in line else "fallback"
    print(group + "-0 Running" if nodes(group) else " Pending", end="")
elif "delete pod" in line:
    state["deleted"] = now
else:
    sys.exit("unexpected kubectl " + line)
state_file.write_text(json.dumps(state))
'''


class NodesLiveTest(unittest.TestCase):
    def run_script(self, mode):
        with tempfile.TemporaryDirectory(prefix="nodes-live-") as temporary:
            work = pathlib.Path(temporary)
            (work / "kubectl").write_text(STUB.format(python=sys.executable), encoding="utf-8")
            (work / "kubectl").chmod(0o755)
            (work / "clock.sh").write_text(CLOCK, encoding="utf-8")
            env = {**os.environ, "PATH": f"{work}:{os.environ['PATH']}", "MODE": mode, "STUB_DIR": str(work),
                   "BASH_ENV": str(work / "clock.sh"), "KUBECONFIG": str(work / "kubeconfig")}
            return subprocess.run(["bash", str(SCRIPT)], env=env, capture_output=True, encoding="utf-8",
                                  check=False, timeout=120)

    def assert_fails(self, mode, message):
        result = self.run_script(mode)
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn(message, result.stderr)

    def test_scale_up_fallback_and_removal_pass(self):
        result = self.run_script("ok")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        for text in ("PASS: scale-up", "PASS: fallback to a regular server", "PASS: empty nodes removed"):
            self.assertIn(text, result.stdout)

    def test_no_scale_up_fails(self):
        self.assert_fails("no-scale-up", "no node in shared-preemptible")

    def test_a_regular_server_first_fails(self):
        self.assert_fails("regular-first", "while temporary ones are available")

    def test_an_early_fallback_fails(self):
        self.assert_fails("early-fallback", "ordered after only")

    def test_no_fallback_fails(self):
        self.assert_fails("no-fallback", "no regular server after the provisioning timeout")

    def test_a_failed_server_that_stays_fails(self):
        self.assert_fails("failed-server-stays", "the failed temporary server was not removed")

    def test_an_early_removal_fails(self):
        self.assert_fails("early-removal", "removed after only")

    def test_a_node_that_stays_fails(self):
        self.assert_fails("never-removed", "the empty temporary node was not removed")


if __name__ == "__main__":
    unittest.main()
