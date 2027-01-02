#!/usr/bin/env python3
"""judge_server.py <manifest> -- <command...>: starts the judge of a trusted manifest, runs the command and removes the judge.

Returns the exit code of the command, or 2 when the judge or the command cannot run.
"""

import os
import pathlib
import signal
import subprocess
import sys
import time

try:
    import yaml

    import evaluate
# An uncaught error exits with 1, which the caller reads as a blocked candidate.
except ImportError as error:
    print(f"judge_server: {error}", file=sys.stderr)
    sys.exit(2)

NAME, NAMESPACE, PORT = "model-judge", "model-tests", 8000
KINDS = ("Deployment", "Service")


def load(manifest):
    objects = [o for o in yaml.safe_load_all(manifest.read_text(encoding="utf-8")) if o]
    # The account may only manage these two, and removal finds them by name.
    if sorted(o["kind"] for o in objects) != sorted(KINDS) or any(
            o["metadata"]["name"] != NAME or o["metadata"].get("namespace", NAMESPACE) != NAMESPACE for o in objects):
        raise evaluate.Rejected(f"the manifest must hold one Deployment and one Service named {NAME} in {NAMESPACE}")
    return objects


def call(command):
    env = {**os.environ, "JUDGE_URL": f"http://{NAME}.{NAMESPACE}.svc:{PORT}"}
    child = subprocess.Popen(command, env=env)
    try:
        code = child.wait()
    except BaseException:
        # The command removes what it created itself, so it gets the signal and time before it is killed.
        child.terminate()
        try:
            child.wait(timeout=20)
        except subprocess.TimeoutExpired:
            child.kill()
        raise
    return code if code >= 0 else 2


def run(manifest, command, cluster, timeout=3600, sleep=time.sleep):
    try:
        objects = load(manifest)
        # A run that was killed could not remove its judge.
        evaluate.remove(cluster, [NAME], sleep, KINDS)
        try:
            for obj in objects:
                cluster.create(obj)
            evaluate.wait_ready(cluster, NAME, timeout, sleep)
            return call(command)
        finally:
            evaluate.remove(cluster, [NAME], sleep, KINDS)
    except Exception as error:
        print(f"judge_server: {error if isinstance(error, evaluate.Rejected) else type(error).__name__}", file=sys.stderr)
        return 2


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) < 3 or argv[1] != "--":
        print("usage: judge_server.py <manifest> -- <command...>", file=sys.stderr)
        return 2
    signal.signal(signal.SIGTERM, evaluate.stop)
    return run(pathlib.Path(argv[0]), argv[2:], evaluate.Cluster(NAMESPACE))


if __name__ == "__main__":
    sys.exit(main())
