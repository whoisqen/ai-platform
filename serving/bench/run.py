#!/usr/bin/env python3
"""Runs the benchmark matrix: vLLM server on localhost, `vllm bench serve`, result records."""

import argparse
import importlib.metadata
import json
import os
import pathlib
import re
import signal
import socket
import subprocess
import sys
import time
import urllib.request

import report

# No vLLM or Hugging Face telemetry; matplotlib renders without a display.
ENV = {"VLLM_NO_USAGE_STATS": "1", "DO_NOT_TRACK": "1", "HF_HUB_DISABLE_TELEMETRY": "1", "MPLBACKEND": "Agg"}
START_TIMEOUT = 900
BENCH_TIMEOUT = 1800


def parse_log(text):
    found = {}
    for key, pattern in (
        ("weights_gib", r"Model loading took ([0-9.]+) GiB"),
        ("kv_cache_gib", r"Available KV cache memory: ([0-9.]+) GiB"),
    ):
        match = re.search(pattern, text)
        if not match:
            raise report.ResultError(f"server log has no {key}")
        found[key] = float(match.group(1))
    return found


def parse_metrics(text):
    def total(name):
        return int(sum(float(v) for v in re.findall(rf"^vllm:{name}_total(?:\{{.*\}})? (\S+)", text, re.MULTILINE)))

    return {"queries": total("prefix_cache_queries"), "hits": total("prefix_cache_hits")}


def gpu_info():
    fields = "name,driver_version,memory.total,memory.used"
    line = subprocess.run(
        ["nvidia-smi", "-i", "0", f"--query-gpu={fields}", "--format=csv,noheader,nounits"],
        check=True, capture_output=True, text=True,
    ).stdout.strip()
    name, driver, total, used = (part.strip() for part in line.split(","))
    return {"name": name, "driver": driver, "memory_total_mib": int(total), "memory_used_mib": int(used)}


def fetch(port, path):
    # no proxy from the environment: the request stays on localhost
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(f"http://{report.HOST}:{port}{path}", timeout=10) as response:
        return response.read().decode()


def wait_ready(server, port):
    deadline = time.monotonic() + START_TIMEOUT
    while time.monotonic() < deadline:
        if server.poll() is not None:
            raise report.ResultError(f"server exited with code {server.returncode}")
        try:
            fetch(port, "/health")
            return
        except OSError:
            time.sleep(5)
    raise report.ResultError("server did not become ready in time")


def stop(server):
    # own process group: the server together with its workers
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(server.pid, sig)
        except ProcessLookupError:
            break
        try:
            server.wait(timeout=60)
        except subprocess.TimeoutExpired:
            pass
    server.wait()
    time.sleep(10)


def run_case(matrix, case, model_dir, results, vllm):
    port = matrix["server"]["port"]
    with socket.socket() as probe:
        if probe.connect_ex((report.HOST, port)) == 0:
            raise report.ResultError(f"port {port} is already in use")
    log_path = results / f"{case['id']}.server.log"
    env = {**os.environ, **ENV, "HF_HUB_OFFLINE": "1"}
    with log_path.open("w", encoding="utf-8") as log:
        server = subprocess.Popen(
            [vllm, *report.serve_args(matrix, case, model_dir)],
            stdout=log, stderr=subprocess.STDOUT, env=env, start_new_session=True,
        )
        try:
            wait_ready(server, port)
            subprocess.run(
                [vllm, *report.bench_args(matrix, case, model_dir, str(results))],
                check=True, env=env, timeout=BENCH_TIMEOUT,
            )
            gpu = gpu_info()
            cache = parse_metrics(fetch(port, "/metrics"))
        except Exception:
            print("\n".join(log_path.read_text(errors="replace").splitlines()[-60:]), file=sys.stderr)
            raise
        finally:
            stop(server)
    record = {
        "case": case["id"],
        "config": {key: case[key] for key in report.PARAMS},
        "vllm": importlib.metadata.version("vllm"),
        "revision": matrix["models"][case["model"]]["revision"],
        "gpu": {**gpu, **parse_log(log_path.read_text(errors="replace"))},
        "prefix_cache": cache,
        "bench": json.loads((results / f"{case['id']}.bench.json").read_text(encoding="utf-8")),
    }
    (results / f"{case['id']}.json").write_text(json.dumps(record, indent=2), encoding="utf-8")
    report.validate(matrix, case, record)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--results", required=True)
    args = parser.parse_args(argv)
    os.environ.update(ENV)
    # available only in an environment with vLLM
    from huggingface_hub import snapshot_download

    matrix = report.load_matrix()
    results = pathlib.Path(args.results).resolve()
    results.mkdir(parents=True, exist_ok=True)
    vllm = str(pathlib.Path(sys.executable).with_name("vllm"))
    model_dirs = {
        name: snapshot_download(model["repo"], revision=model["revision"], token=False)
        for name, model in matrix["models"].items()
    }
    for case in report.cases(matrix):
        print(f"=== {case['id']}", flush=True)
        run_case(matrix, case, model_dirs[case["model"]], results, vllm)
    return 0


if __name__ == "__main__":
    sys.exit(main())
