"""Checks component_stop_test.sh with a fake kubectl and a fake load; no cluster."""

import os
import pathlib
import subprocess
import tempfile
import textwrap
import unittest

SCRIPT = pathlib.Path(__file__).resolve().parent / "component_stop_test.sh"

KUBECTL = textwrap.dedent("""\
    #!/usr/bin/env bash
    echo "$*" >>"$FAKE_DIR/calls"
    pod() { # name ready [deletion time]
      printf '{"metadata":{"name":"%s"%s},"status":{"conditions":[{"type":"Ready","status":"%s"}]}}' \
        "$1" "${3:+,\\"deletionTimestamp\\":\\"$3\\"}" "$2"
    }
    case "$*" in
      "config current-context") echo "${FAKE_CONTEXT:-admin@ai-platform-local}" ;;
      *" get pods "*)
        items=$(pod starting False),$(pod leaving True 2026-01-01T00:00:00Z)
        if [[ ! -e $FAKE_DIR/deleted ]]; then
          for n in $(seq "${FAKE_PODS:-2}"); do items+=,$(pod "pod-$n" True); done
        else
          items+=,$(pod pod-2 True)
          if [[ ${FAKE_REPLACE:-1} == 1 ]]; then items+=,$(pod pod-3 True); fi
        fi
        printf '{"items":[%s]}\\n' "$items" ;;
      *" delete pod "*) touch "$FAKE_DIR/deleted" ;;
      *) exit 2 ;;
    esac
    """)

LOAD = textwrap.dedent("""\
    #!/usr/bin/env bash
    echo "PHASES=$PHASES" >"$FAKE_DIR/load.log"
    sleep "${FAKE_LOAD_SECONDS:-4}"
    exit "${FAKE_LOAD_STATUS:-0}"
    """)


class ComponentStopTest(unittest.TestCase):
    def run_script(self, **extra):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        root = pathlib.Path(work.name)
        for name, body in (("kubectl", KUBECTL), ("load", LOAD)):
            (root / name).write_text(body)
            (root / name).chmod(0o755)
        (root / "kubeconfig").write_text("fake")
        env = {
            "PATH": f"{root}:{os.environ['PATH']}",
            "AIP_DIR": str(root),
            "FAKE_DIR": str(root),
            "LOAD_CMD": str(root / "load"),
            "STOP_AFTER": "1",
            "RECOVERY_SECONDS": "2",
            **extra,
        }
        result = subprocess.run(["bash", str(SCRIPT)], env=env, capture_output=True, text=True, timeout=60)
        calls = (root / "calls").read_text().splitlines() if (root / "calls").exists() else []
        return result, [c for c in calls if " delete " in c]

    def assert_refused(self, result, message):
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn(message, result.stderr)

    def test_stops_one_gateway_pod_under_load(self):
        result, deletes = self.run_script()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(len(deletes), 1)
        self.assertIn("-n envoy-gateway-system delete pod pod-1", deletes[0])
        self.assertIn("PASS", result.stdout)

    def test_stops_one_model_server_pod(self):
        result, deletes = self.run_script(COMPONENT="model", MODEL="local-simulator")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("-n models delete pod pod-1", deletes[0])

    def test_refuses_a_single_replica(self):
        result, deletes = self.run_script(FAKE_PODS="1")
        self.assert_refused(result, "at least 2 ready pods")
        self.assertEqual(deletes, [])

    def test_refuses_a_foreign_cluster(self):
        result, deletes = self.run_script(FAKE_CONTEXT="admin@someone-else")
        self.assert_refused(result, "not an ai-platform cluster")
        self.assertEqual(deletes, [])

    def test_fails_when_the_load_fails(self):
        result, _ = self.run_script(FAKE_LOAD_STATUS="99")
        self.assert_refused(result, "load criteria")

    def test_fails_when_the_load_ends_before_the_stop(self):
        result, deletes = self.run_script(FAKE_LOAD_SECONDS="0")
        self.assert_refused(result, "ended before")
        self.assertEqual(deletes, [])

    def test_fails_without_a_replacement_pod(self):
        result, _ = self.run_script(FAKE_REPLACE="0")
        self.assert_refused(result, "did not recover")


if __name__ == "__main__":
    unittest.main()
