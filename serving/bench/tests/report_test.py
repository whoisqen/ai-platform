#!/usr/bin/env python3
"""Benchmark result format, matrix and price per million tokens."""

import copy
import json
import pathlib
import re
import sys
import tempfile
import unittest

BENCH = pathlib.Path(__file__).resolve().parents[1]
ROOT = BENCH.parents[1]
sys.path.insert(0, str(BENCH))

import report  # noqa: E402
import run  # noqa: E402


def record(case):
    """Made-up record of one case: the numbers are not measurements."""
    cached = case["prefix_cache"]
    return {
        "case": case["id"],
        "config": {key: case[key] for key in report.PARAMS},
        "vllm": MATRIX["vllm"],
        "revision": MATRIX["models"][case["model"]]["revision"],
        "gpu": {
            "name": "Tesla T4",
            "driver": "000.00",
            "memory_total_mib": 15360,
            "memory_used_mib": 13000,
            "weights_gib": 2.9,
            "kv_cache_gib": 9.1,
        },
        "prefix_cache": {"queries": 1000 if cached else 0, "hits": 700 if cached else 0},
        "bench": {
            "completed": MATRIX["workload"]["num_prompts"],
            "failed": 0,
            "duration": 10.0,
            "max_concurrency": case["concurrency"],
            "total_input_tokens": 32768,
            "total_output_tokens": 8192,
            "output_throughput": 1000.0,
            "total_token_throughput": 4000.0,
            "mean_ttft_ms": 120.0,
            "p95_ttft_ms": 250.0,
            "mean_tpot_ms": 20.0,
        },
    }


MATRIX = report.load_matrix()


class MatrixTest(unittest.TestCase):
    def test_four_axes(self):
        self.assertEqual(
            {axis["name"] for axis in MATRIX["axes"]},
            {"batching", "prefix-cache", "context", "quantization"},
        )

    def test_one_parameter_changes_within_axis(self):
        for axis in MATRIX["axes"]:
            cases = [c for c in report.cases(MATRIX) if c["axis"] == axis["name"]]
            self.assertGreater(len(cases), 1)
            for key in report.PARAMS:
                values = {case[key] for case in cases}
                self.assertEqual(len(values) > 1, key == axis["param"], (axis["name"], key))

    def test_case_ids_are_unique(self):
        ids = [case["id"] for case in report.cases(MATRIX)]
        self.assertEqual(len(ids), len(set(ids)))

    def test_context_fits_window(self):
        window = MATRIX["server"]["max_model_len"]
        for case in report.cases(MATRIX):
            total = case["prefix_len"] + case["input_len"] + MATRIX["workload"]["output_len"]
            self.assertLess(total, window, case["id"])

    def test_models_are_pinned_and_open(self):
        for name, model in MATRIX["models"].items():
            self.assertRegex(model["revision"], r"^[0-9a-f]{40}$", name)
            self.assertTrue(model["repo"].startswith("Qwen/"), name)
            self.assertEqual(model["license"], "apache-2.0", name)

    def test_vllm_matches_chart(self):
        values = (ROOT / "serving/chart/values.yaml").read_text(encoding="utf-8")
        tag = re.search(r"vllm-openai:v([0-9.]+)@", values).group(1)
        self.assertEqual(MATRIX["vllm"], tag)


class CommandTest(unittest.TestCase):
    def test_plots_need_no_display(self):
        self.assertEqual(run.ENV["MPLBACKEND"], "Agg")

    def test_server_listens_on_localhost_only(self):
        for case in report.cases(MATRIX):
            args = report.serve_args(MATRIX, case, "/models/x")
            self.assertEqual(args[args.index("--host") + 1], "127.0.0.1")
            self.assertEqual(args[args.index("--dtype") + 1], "float16")

    def test_prefix_cache_is_explicit(self):
        for case in report.cases(MATRIX):
            args = report.serve_args(MATRIX, case, "/models/x")
            on = "--enable-prefix-caching" in args
            off = "--no-enable-prefix-caching" in args
            self.assertEqual((on, off), (case["prefix_cache"], not case["prefix_cache"]))

    def test_bench_args(self):
        case = report.cases(MATRIX)[0]
        args = report.bench_args(MATRIX, case, "/models/x", "/results")
        for flag, value in (
            ("--host", "127.0.0.1"),
            ("--tokenizer", "/models/x"),
            ("--dataset-name", "random"),
            ("--random-input-len", case["input_len"]),
            ("--random-prefix-len", case["prefix_len"]),
            ("--max-concurrency", case["concurrency"]),
            ("--result-filename", case["id"] + ".bench.json"),
        ):
            self.assertEqual(args[args.index(flag) + 1], str(value), flag)
        self.assertIn("--ignore-eos", args)
        self.assertIn("--save-result", args)


class FormatTest(unittest.TestCase):
    def setUp(self):
        self.case = next(c for c in report.cases(MATRIX) if not c["prefix_cache"])
        self.cached = next(c for c in report.cases(MATRIX) if c["prefix_cache"])

    def assert_rejected(self, broken, case=None):
        with self.assertRaises(report.ResultError):
            report.validate(MATRIX, case or self.case, broken)

    def test_valid_record(self):
        report.validate(MATRIX, self.case, record(self.case))
        report.validate(MATRIX, self.cached, record(self.cached))

    def test_missing_fields(self):
        for section, key in (
            ("bench", "output_throughput"),
            ("bench", "p95_ttft_ms"),
            ("gpu", "memory_used_mib"),
            ("gpu", "weights_gib"),
            ("prefix_cache", "hits"),
        ):
            broken = record(self.case)
            del broken[section][key]
            self.assert_rejected(broken)

    def test_bad_values(self):
        for section, key, value in (
            ("bench", "failed", 1),
            ("bench", "completed", 1),
            ("bench", "output_throughput", 0),
            ("bench", "mean_ttft_ms", None),
            ("bench", "max_concurrency", 999),
            ("gpu", "memory_used_mib", "13000"),
        ):
            broken = record(self.case)
            broken[section][key] = value
            self.assert_rejected(broken)

    def test_stale_config_and_versions(self):
        for key, value in (("vllm", "0.0.1"), ("revision", "0" * 40), ("case", "other")):
            broken = record(self.case)
            broken[key] = value
            self.assert_rejected(broken)
        broken = record(self.case)
        broken["config"]["input_len"] += 1
        self.assert_rejected(broken)

    def test_prefix_cache_must_match_setting(self):
        cold = record(self.cached)
        cold["prefix_cache"]["hits"] = 0
        self.assert_rejected(cold, self.cached)
        leaked = record(self.case)
        leaked["prefix_cache"] = {"queries": 10, "hits": 5}
        self.assert_rejected(leaked)


class PriceTest(unittest.TestCase):
    def test_price_per_million_tokens(self):
        self.assertAlmostEqual(report.price_per_million(1000, 3.6), 1.0)
        self.assertAlmostEqual(report.price_per_million(250, 0.9), 1.0)

    def test_rejects_zero(self):
        for speed, price in ((0, 1), (100, 0), (100, -1), (100, float("nan"))):
            with self.assertRaises(report.ResultError):
                report.price_per_million(speed, price)


class ServerOutputTest(unittest.TestCase):
    """Log and metric lines shortened from the vLLM format, numbers are made up."""

    def test_memory_from_log(self):
        log = (
            "INFO 01-01 [model_runner.py:1] Model loading took 2.89 GiB memory and 9.1 seconds\n"
            "INFO 01-01 [gpu_worker.py:2] Available KV cache memory: 9.05 GiB\n"
        )
        self.assertEqual(run.parse_log(log), {"weights_gib": 2.89, "kv_cache_gib": 9.05})

    def test_log_without_memory_fails(self):
        with self.assertRaises(report.ResultError):
            run.parse_log("INFO nothing here\n")

    def test_prefix_cache_counters(self):
        metrics = (
            "# HELP vllm:prefix_cache_queries_total Prefix cache queries.\n"
            'vllm:prefix_cache_queries_total{engine="0",model_name="m"} 1000.0\n'
            'vllm:prefix_cache_hits_total{engine="0",model_name="m"} 750.0\n'
            'vllm:external_prefix_cache_hits_total{engine="0",model_name="m"} 5.0\n'
        )
        self.assertEqual(run.parse_metrics(metrics), {"queries": 1000, "hits": 750})


class ReportTest(unittest.TestCase):
    def write(self, directory, cases):
        for case in cases:
            path = pathlib.Path(directory, case["id"] + ".json")
            path.write_text(json.dumps(record(case)), encoding="utf-8")

    def test_report_covers_every_case(self):
        with tempfile.TemporaryDirectory() as directory:
            self.write(directory, report.cases(MATRIX))
            text = report.render(MATRIX, report.load_records(MATRIX, directory), 3.6, "USD")
        for axis in MATRIX["axes"]:
            self.assertIn(f"## {axis['title']}", text)
        self.assertIn("3.6 USD", text)
        # 1000 and 4000 tokens per second at 3.6 per hour
        self.assertIn("| 1.000 | 0.250 |", text)

    def test_missing_case_fails(self):
        with tempfile.TemporaryDirectory() as directory:
            self.write(directory, report.cases(MATRIX)[1:])
            with self.assertRaises(report.ResultError):
                report.load_records(MATRIX, directory)


class NotebookTest(unittest.TestCase):
    def setUp(self):
        notebook = json.loads((BENCH / "colab.ipynb").read_text(encoding="utf-8"))
        self.cells = notebook["cells"]
        self.code = "\n".join("".join(c["source"]) for c in self.cells if c["cell_type"] == "code")

    def test_no_saved_outputs(self):
        for cell in self.cells:
            if cell["cell_type"] == "code":
                self.assertEqual((cell["outputs"], cell["execution_count"]), ([], None))

    def test_no_external_access_or_secrets(self):
        for word in ("ngrok", "cloudflared", "localtunnel", "proxy_port", "0.0.0.0", "--share",
                     "userdata", "drive.mount", "HF_TOKEN", "getpass", "ssh "):
            self.assertNotIn(word.lower(), self.code.lower())

    def test_failed_command_stops_the_run(self):
        for cell in self.cells:
            if cell["cell_type"] != "code":
                continue
            source = "".join(cell["source"])
            self.assertNotRegex(source, r"(?m)^\s*!")
            if source.startswith("%%bash"):
                self.assertEqual(source.splitlines()[1], "set -euo pipefail")

    def test_runs_matrix_and_report(self):
        for text in ("serving/bench/run.py", "serving/bench/report.py", "--hour-price",
                     "--require-hashes", "serving/bench/requirements.txt", "HOUR_PRICE = None"):
            self.assertIn(text, self.code)

    def test_dependencies_are_locked(self):
        lock = (BENCH / "requirements.txt").read_text(encoding="utf-8")
        self.assertIn(f"\nvllm=={MATRIX['vllm']} \\\n", "\n" + lock)
        for line in lock.splitlines():
            if line and not line.startswith((" ", "#")):
                self.assertRegex(line, r"^[A-Za-z0-9_.\[\]-]+==\S+.* \\$")


if __name__ == "__main__":
    unittest.main()
