#!/usr/bin/env python3
"""Checks that the simulator and vLLM name metrics identically (006 T004)."""

import concurrent.futures
import json
import os
import pathlib
import re
import subprocess
import time
import unittest
import urllib.error
import urllib.request
import uuid

ROOT = pathlib.Path(__file__).resolve().parents[2]
VALUES = ROOT / "serving" / "chart" / "values.yaml"
OBSERVABILITY = ROOT / "observability"

# Lists copied from the code of the tags; changing an image tag requires rechecking them.
# https://github.com/vllm-project/vllm/blob/v0.36.0/vllm/v1/metrics/loggers.py
VLLM_TAG = "v0.36.0"
# https://github.com/llm-d/llm-d-inference-sim/blob/v1.1.0/pkg/engine/vllm/metrics.go
# https://github.com/llm-d/llm-d-inference-sim/blob/v1.1.0/docs/metrics.md
SIMULATOR_TAG = "v1.1.0"

# Name in /metrics: (type, labels); None means labels from configuration.
VLLM = {
    "vllm:admission_rejections_total": ("counter", ("model_name", "reason")),
    "vllm:cache_config_info": ("gauge", None),
    "vllm:corrupted_requests_total": ("counter", ("model_name", "engine")),
    "vllm:e2e_request_latency_seconds": ("histogram", ("model_name", "engine")),
    "vllm:engine_sleep_state": ("gauge", ("model_name", "engine", "sleep_state")),
    "vllm:external_prefix_cache_hits_total": ("counter", ("model_name", "engine")),
    "vllm:external_prefix_cache_queries_total": ("counter", ("model_name", "engine")),
    "vllm:generation_tokens_total": ("counter", ("model_name", "engine")),
    "vllm:inter_token_latency_seconds": ("histogram", ("model_name", "engine")),
    "vllm:iteration_tokens_total": ("histogram", ("model_name", "engine")),
    "vllm:kv_block_idle_before_evict_seconds": ("histogram", ("model_name", "engine")),
    "vllm:kv_block_lifetime_seconds": ("histogram", ("model_name", "engine")),
    "vllm:kv_block_reuse_gap_seconds": ("histogram", ("model_name", "engine")),
    "vllm:kv_cache_usage_perc": ("gauge", ("model_name", "engine")),
    "vllm:lora_requests_info": ("gauge", ("max_lora", "waiting_lora_adapters", "running_lora_adapters")),
    "vllm:mm_cache_hits_total": ("counter", ("model_name", "engine")),
    "vllm:mm_cache_queries_total": ("counter", ("model_name", "engine")),
    "vllm:num_preemptions_total": ("counter", ("model_name", "engine")),
    "vllm:num_requests_kv_fetch_by_stage": ("gauge", ("model_name", "engine", "stage")),
    "vllm:num_requests_running": ("gauge", ("model_name", "engine")),
    "vllm:num_requests_waiting": ("gauge", ("model_name", "engine")),
    "vllm:num_requests_waiting_by_reason": ("gauge", ("model_name", "engine", "reason")),
    "vllm:prefix_cache_hits_total": ("counter", ("model_name", "engine")),
    "vllm:prefix_cache_queries_total": ("counter", ("model_name", "engine")),
    "vllm:prompt_tokens_by_source_total": ("counter", ("model_name", "engine", "source")),
    "vllm:prompt_tokens_cached_by_source_total": ("counter", ("model_name", "engine", "source")),
    "vllm:prompt_tokens_cached_total": ("counter", ("model_name", "engine")),
    "vllm:prompt_tokens_total": ("counter", ("model_name", "engine")),
    "vllm:request_decode_time_seconds": ("histogram", ("model_name", "engine")),
    "vllm:request_generation_tokens": ("histogram", ("model_name", "engine")),
    "vllm:request_inference_time_seconds": ("histogram", ("model_name", "engine")),
    "vllm:request_max_num_generation_tokens": ("histogram", ("model_name", "engine")),
    "vllm:request_num_preemptions": ("histogram", ("model_name", "engine")),
    "vllm:request_params_max_tokens": ("histogram", ("model_name", "engine")),
    "vllm:request_params_n": ("histogram", ("model_name", "engine")),
    "vllm:request_prefill_kv_computed_tokens": ("histogram", ("model_name", "engine")),
    "vllm:request_prefill_time_seconds": ("histogram", ("model_name", "engine")),
    "vllm:request_prompt_tokens": ("histogram", ("model_name", "engine")),
    "vllm:request_queue_time_seconds": ("histogram", ("model_name", "engine")),
    "vllm:request_success_total": ("counter", ("model_name", "engine", "finished_reason")),
    "vllm:request_time_per_output_token_seconds": ("histogram", ("model_name", "engine")),
    "vllm:time_to_first_token_seconds": ("histogram", ("model_name", "engine")),
    "vllm:watermark_requests_total": ("counter", ("model_name", "engine", "status")),
}
SIMULATOR = {
    "vllm:cache_config_info": ("gauge", None),
    "vllm:e2e_request_latency_seconds": ("histogram", ("model_name",)),
    "vllm:generation_tokens_total": ("counter", ("model_name",)),
    "vllm:inter_token_latency_seconds": ("histogram", ("model_name",)),
    "vllm:kv_cache_usage_perc": ("gauge", ("model_name",)),
    "vllm:lora_requests_info": ("gauge", ("max_lora", "running_lora_adapters", "waiting_lora_adapters")),
    "vllm:num_preemptions_total": ("counter", ("model_name",)),
    "vllm:num_requests_running": ("gauge", ("model_name",)),
    "vllm:num_requests_waiting": ("gauge", ("model_name",)),
    "vllm:prefix_cache_hits_total": ("counter", ("model_name",)),
    "vllm:prefix_cache_queries_total": ("counter", ("model_name",)),
    "vllm:prompt_tokens_by_source_total": ("counter", ("model_name", "source")),
    "vllm:prompt_tokens_cached_total": ("counter", ("model_name",)),
    "vllm:prompt_tokens_total": ("counter", ("model_name",)),
    "vllm:request_decode_time_seconds": ("histogram", ("model_name",)),
    "vllm:request_generation_tokens": ("histogram", ("model_name",)),
    "vllm:request_inference_time_seconds": ("histogram", ("model_name",)),
    "vllm:request_max_num_generation_tokens": ("histogram", ("model_name",)),
    "vllm:request_params_max_tokens": ("histogram", ("model_name",)),
    "vllm:request_prefill_time_seconds": ("histogram", ("model_name",)),
    "vllm:request_prompt_tokens": ("histogram", ("model_name",)),
    "vllm:request_queue_time_seconds": ("histogram", ("model_name",)),
    "vllm:request_success_total": ("counter", ("model_name", "finished_reason")),
    "vllm:request_time_per_output_token_seconds": ("histogram", ("model_name",)),
    "vllm:time_per_output_token_seconds": ("histogram", ("model_name",)),
    "vllm:time_to_first_token_seconds": ("histogram", ("model_name",)),
}

# Exist only in the simulator, so these names are forbidden in panels and rules.
SIMULATOR_ONLY = {
    # loggers.py v0.36.0 does not have it: there are request_time_per_output_token_seconds and inter_token_latency_seconds.
    "vllm:time_per_output_token_seconds",
}

SUFFIXES = ("_bucket", "_sum", "_count")
NAME = re.compile(r"vllm:[a-z0-9_]+")


def image(key):
    found = re.search(rf"^  {key}: (\S+:(?:server-)?(v[\d.]+)@sha256:[0-9a-f]{{64}})$", VALUES.read_text(encoding="utf-8"), re.M)
    assert found, f"{VALUES}: image {key} has no tag and digest"
    return found.group(1), found.group(2)


def family(name, known):
    """Family name of a series: histogram suffixes are stripped only for histograms."""
    for suffix in SUFFIXES:
        base = name.removesuffix(suffix)
        if base != name and known.get(base, ("",))[0] == "histogram":
            return base
    return name


def queries():
    """Texts of files that contain PromQL queries."""
    paths = [*OBSERVABILITY.glob("dashboards/*.json"), *OBSERVABILITY.glob("alerts/*.yaml")]
    paths += (ROOT / "serving" / "chart" / "templates").glob("*.yaml")
    for path in sorted(paths):
        yield path.relative_to(ROOT), path.read_text(encoding="utf-8")


class SourcesTest(unittest.TestCase):
    def test_lists_match_the_pinned_images(self):
        self.assertEqual(image("vllm")[1], VLLM_TAG)
        self.assertEqual(image("simulator")[1], SIMULATOR_TAG)

    def test_simulator_names_and_types_exist_in_vllm(self):
        self.assertTrue(SIMULATOR, "simulator list is empty")
        missing = sorted(set(SIMULATOR) - set(VLLM) - set(SIMULATOR_ONLY))
        self.assertEqual(missing, [], "in the simulator but not in vLLM")
        for name in set(SIMULATOR) & set(VLLM):
            with self.subTest(name):
                self.assertEqual(SIMULATOR[name][0], VLLM[name][0])

    def test_exceptions_are_still_real(self):
        for name in SIMULATOR_ONLY:
            with self.subTest(name):
                self.assertIn(name, SIMULATOR)
                self.assertNotIn(name, VLLM)

    def test_labels_differ_only_by_engine(self):
        for name in sorted(set(SIMULATOR) & set(VLLM)):
            simulator, vllm = SIMULATOR[name][1], VLLM[name][1]
            if simulator is not None and vllm is not None:
                with self.subTest(name):
                    self.assertEqual(set(simulator), set(vllm) - {"engine"})

    def test_model_metrics_listed_for_the_platform_exist_in_both(self):
        text = (OBSERVABILITY / "README.md").read_text(encoding="utf-8")
        rows = [line.split("|") for line in text.split("## Моделі")[1].split("llama.cpp у")[0].splitlines() if line.startswith("| `model.")]
        names = set()
        for row in rows:
            # the yes value may have a qualification after a comma
            if row[3].strip().split(",")[0] in ("так", "чисельник"):
                names.update(NAME.findall(row[2]))
        self.assertGreaterEqual(len(names), 9, "model table was not read")
        self.assertLessEqual({"vllm:prefix_cache_hits_total", "vllm:prefix_cache_queries_total"}, names)
        self.assertEqual(sorted(names - set(VLLM)), [], "missing in vLLM")
        self.assertEqual(sorted(names - set(SIMULATOR)), [], "missing in the simulator")

    def test_queries_use_only_shared_names(self):
        seen = set()
        for path, text in queries():
            for name in NAME.findall(text):
                with self.subTest(f"{path}: {name}"):
                    base = family(name, VLLM)
                    seen.add(base)
                    self.assertIn(base, VLLM)
                    self.assertIn(base, SIMULATOR)
        self.assertTrue(seen, "no query with model metrics found")

    def test_queries_do_not_depend_on_the_engine_label(self):
        # The simulator has no engine label.
        used = re.compile(r"\{[^{}\n]*\bengine\s*[=!]|\b(?:by|without|on|ignoring|group_left|group_right)\s*\([^)]*\bengine\b|\{\{\s*engine\s*\}\}")
        for path, text in queries():
            if "vllm:" in text:
                with self.subTest(str(path)):
                    self.assertIsNone(used.search(text))


@unittest.skipUnless(os.environ.get("SIMULATOR_LIVE") == "1", "live simulator: SIMULATOR_LIVE=1, Docker is required")
class LiveSimulatorTest(unittest.TestCase):
    """Runs the image from the chart and compares /metrics with the list."""

    @classmethod
    def setUpClass(cls):
        cls.container = f"metrics-test-{uuid.uuid4().hex[:8]}"
        cls.addClassCleanup(subprocess.run, ["docker", "rm", "-f", cls.container], capture_output=True)
        subprocess.run(
            ["docker", "run", "-d", "--name", cls.container, "--memory", "512m", "--cpus", "1",
             "--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--user", "65532:65532",
             "--tmpfs", "/tmp", "-e", "HOME=/tmp", "-e", "POD_IP=127.0.0.1", "-p", "127.0.0.1::8000", image("simulator")[0],
             "--model", "example-chat", "--served-model-name", "example-chat", "--port", "8000",
             # without KV cache the simulator exposes no prefix_cache metrics; the chart enables it only via extraArgs
             "--max-model-len", "4096", "--enable-kvcache"],
            check=True, capture_output=True, timeout=300,
        )
        port = subprocess.run(["docker", "port", cls.container, "8000/tcp"], check=True, capture_output=True, text=True)
        cls.url = "http://" + port.stdout.split()[0]
        deadline = time.monotonic() + 60
        while True:
            try:
                urllib.request.urlopen(cls.url + "/health/ready", timeout=2).close()
                break
            except (urllib.error.URLError, ConnectionError, TimeoutError):
                if time.monotonic() > deadline:
                    logs = subprocess.run(["docker", "logs", "--tail", "20", cls.container], capture_output=True, text=True)
                    raise AssertionError("simulator is not ready:\n" + logs.stdout + logs.stderr)
                time.sleep(0.5)
        # without ignore_eos the answer may have one token and inter-token histograms would not appear
        body = json.dumps({"model": "example-chat", "max_tokens": 8, "ignore_eos": True, "messages": [{"role": "user", "content": "hi"}]})
        request = urllib.request.Request(cls.url + "/v1/chat/completions", body.encode(), {"Content-Type": "application/json"})
        urllib.request.urlopen(request, timeout=30).close()
        time.sleep(1)
        with urllib.request.urlopen(cls.url + "/metrics", timeout=10) as response:
            cls.exposition = response.read().decode()

    def test_exposed_names_and_types_match_the_list(self):
        exposed = dict(re.findall(r"^# TYPE (vllm:\S+) (\S+)$", self.exposition, re.M))
        # lora_requests_info appears only with configured LoRA.
        expected = {name: kind for name, (kind, _) in SIMULATOR.items() if name != "vllm:lora_requests_info"}
        self.assertEqual(exposed, expected)

    def test_exposed_labels_match_the_list(self):
        samples = re.findall(r"^(vllm:[a-z0-9_]+)\{([^}]*)\}", self.exposition, re.M)
        self.assertTrue(samples)
        for name, labels in samples:
            base = family(name, SIMULATOR)
            with self.subTest(name):
                self.assertIn(base, SIMULATOR)
                if SIMULATOR[base][1] is not None:
                    self.assertEqual(set(re.findall(r'(\w+)="', labels)) - {"le"}, set(SIMULATOR[base][1]))


@unittest.skipUnless(os.environ.get("SIMULATOR_LIVE") == "1", "live simulator: SIMULATOR_LIVE=1, needs Docker")
class OfflineSimulatorTest(unittest.TestCase):
    """local-simulator starts without any egress and reports the queue that KEDA reads."""

    @classmethod
    def setUpClass(cls):
        # plain regex: the make target runs without PyYAML
        text = (ROOT / "serving" / "catalog" / "local" / "local-simulator.yaml").read_text(encoding="utf-8")
        cls.name, model = (re.search(rf"^{key}: (\S+)$", text, re.M)[1] for key in ("name", "model"))
        window = re.search(r"^context: \{window: (\d+)", text, re.M)[1]
        suffix = uuid.uuid4().hex[:8]
        network, cls.container = f"offline-net-{suffix}", f"offline-sim-{suffix}"
        # cleanups run in reverse order: the container goes before the network
        cls.addClassCleanup(subprocess.run, ["docker", "network", "rm", network], capture_output=True)
        cls.addClassCleanup(subprocess.run, ["docker", "rm", "-f", cls.container], capture_output=True)
        # no route out and an unreachable DNS server; silent packet drops of a cluster policy are not reproduced
        subprocess.run(["docker", "network", "create", "--internal", network], check=True, capture_output=True)
        subprocess.run(
            ["docker", "run", "-d", "--name", cls.container, "--network", network, "--dns", "192.0.2.1",
             "--memory", "512m", "--cpus", "1", "--read-only", "--cap-drop", "ALL",
             "--security-opt", "no-new-privileges", "--user", "65532:65532", "--tmpfs", "/tmp",
             "-e", "HOME=/tmp", "-e", "POD_IP=127.0.0.1", image("simulator")[0],
             "--model", model, "--served-model-name", cls.name, "--port", "8000",
             "--max-model-len", window,
             # without a small limit and latency the queue never builds up
             "--max-num-seqs", "2", "--time-to-first-token", "2s", "--inter-token-latency", "100ms"],
            check=True, capture_output=True, timeout=300,
        )
        address = subprocess.run(
            ["docker", "inspect", "-f", "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}", cls.container],
            check=True, capture_output=True, text=True,
        )
        cls.url = f"http://{address.stdout.strip()}:8000"
        deadline = time.monotonic() + 60
        while True:
            try:
                urllib.request.urlopen(cls.url + "/health/ready", timeout=2).close()
                break
            except (urllib.error.URLError, ConnectionError, TimeoutError):
                if time.monotonic() > deadline:
                    logs = subprocess.run(["docker", "logs", "--tail", "20", cls.container], capture_output=True, text=True)
                    raise AssertionError("simulator is not ready:\n" + logs.stdout + logs.stderr)
                time.sleep(0.5)

    def complete(self, _):
        body = {"model": self.name, "max_tokens": 20, "ignore_eos": True, "messages": [{"role": "user", "content": "hi"}]}
        request = urllib.request.Request(self.url + "/v1/chat/completions", json.dumps(body).encode(), {"Content-Type": "application/json"})
        with urllib.request.urlopen(request, timeout=60) as response:
            return response.status

    def test_queue_is_reported_under_the_served_name(self):
        with concurrent.futures.ThreadPoolExecutor(8) as pool:
            answers = pool.map(self.complete, range(8))
            time.sleep(1.5)
            with urllib.request.urlopen(self.url + "/metrics", timeout=10) as response:
                exposition = response.read().decode()
            self.assertEqual(list(answers), [200] * 8)
        waiting = re.search(rf'^vllm:num_requests_waiting\{{model_name="{self.name}"\}} (\S+)$', exposition, re.M)
        self.assertIsNotNone(waiting, "no queue series for the served model name")
        self.assertGreater(float(waiting[1]), 0)


if __name__ == "__main__":
    unittest.main()
