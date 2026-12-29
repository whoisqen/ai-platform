#!/usr/bin/env python3
"""Benchmark matrix, result format and report on top of `vllm bench serve`."""

import argparse
import json
import math
import pathlib
import sys

MATRIX_PATH = pathlib.Path(__file__).with_name("matrix.json")
HOST = "127.0.0.1"
PARAMS = ("model", "prefix_cache", "prefix_len", "input_len", "concurrency")
GPU_NUMBERS = ("memory_total_mib", "memory_used_mib", "weights_gib", "kv_cache_gib")
BENCH_POSITIVE = (
    "duration",
    "total_input_tokens",
    "total_output_tokens",
    "output_throughput",
    "total_token_throughput",
    "mean_ttft_ms",
    "p95_ttft_ms",
    "mean_tpot_ms",
)


class ResultError(Exception):
    pass


def load_matrix(path=MATRIX_PATH):
    return json.loads(pathlib.Path(path).read_text(encoding="utf-8"))


def label(value):
    if isinstance(value, bool):
        return "on" if value else "off"
    return str(value)


def cases(matrix):
    return [
        {
            **matrix["baseline"],
            **axis.get("fixed", {}),
            axis["param"]: value,
            "id": f"{axis['name']}-{label(value)}",
            "axis": axis["name"],
        }
        for axis in matrix["axes"]
        for value in axis["values"]
    ]


def serve_args(matrix, case, model_dir):
    server = matrix["server"]
    cache = "--enable-prefix-caching" if case["prefix_cache"] else "--no-enable-prefix-caching"
    return [
        "serve", model_dir,
        "--served-model-name", server["served_model_name"],
        "--host", HOST,
        "--port", str(server["port"]),
        "--dtype", server["dtype"],
        "--max-model-len", str(server["max_model_len"]),
        "--gpu-memory-utilization", str(server["gpu_memory_utilization"]),
        "--no-enable-log-requests",
        cache,
    ]


def bench_args(matrix, case, model_dir, results):
    server, workload = matrix["server"], matrix["workload"]
    options = {
        "--backend": "openai",
        "--endpoint": "/v1/completions",
        "--host": HOST,
        "--port": server["port"],
        "--model": model_dir,
        "--tokenizer": model_dir,
        "--served-model-name": server["served_model_name"],
        "--dataset-name": "random",
        "--random-input-len": case["input_len"],
        "--random-output-len": workload["output_len"],
        "--random-prefix-len": case["prefix_len"],
        "--num-prompts": workload["num_prompts"],
        "--num-warmups": workload["num_warmups"],
        "--max-concurrency": case["concurrency"],
        "--seed": workload["seed"],
        "--temperature": 0,
        "--metric-percentiles": "50,95,99",
        "--result-dir": results,
        "--result-filename": case["id"] + ".bench.json",
    }
    args = ["bench", "serve", "--ignore-eos", "--save-result"]
    for flag, value in options.items():
        args += [flag, str(value)]
    return args


def is_number(value):
    return type(value) in (int, float) and math.isfinite(value)


def validate(matrix, case, record):
    name = case["id"]

    def require(condition, problem):
        if not condition:
            raise ResultError(f"{name}: {problem}")

    try:
        gpu, cache, bench = record["gpu"], record["prefix_cache"], record["bench"]
        require(record["case"] == name, "record of another case")
        require(record["vllm"] == matrix["vllm"], "different vLLM version")
        require(record["revision"] == matrix["models"][case["model"]]["revision"], "different model revision")
        require(record["config"] == {key: case[key] for key in PARAMS}, "parameters are not from the matrix")
        require(gpu["name"] and gpu["driver"], "card or driver name is missing")
        for key in GPU_NUMBERS:
            require(is_number(gpu[key]) and gpu[key] > 0, f"gpu.{key} must be a positive number")
        for key in BENCH_POSITIVE:
            require(is_number(bench[key]) and bench[key] > 0, f"bench.{key} must be a positive number")
        require(bench["failed"] == 0, "there are failed requests")
        require(bench["completed"] == matrix["workload"]["num_prompts"], "not all requests completed")
        require(bench["max_concurrency"] == case["concurrency"], "different concurrency")
        if case["prefix_cache"]:
            require(cache["hits"] > 0, "cache is on but there are no hits")
        else:
            require(cache["hits"] == 0, "cache is off but there are hits")
    except (KeyError, TypeError) as error:
        raise ResultError(f"{name}: missing field or wrong type: {error}") from error


def load_records(matrix, directory):
    records = {}
    for case in cases(matrix):
        path = pathlib.Path(directory, case["id"] + ".json")
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            raise ResultError(f"{case['id']}: could not read the result: {error}") from error
        validate(matrix, case, record)
        records[case["id"]] = record
    return records


def price_per_million(tokens_per_second, hour_price):
    for value in (tokens_per_second, hour_price):
        if not is_number(value) or value <= 0:
            raise ResultError("throughput and hourly price must be positive numbers")
    return hour_price / (tokens_per_second * 3600) * 1_000_000


def render(matrix, records, hour_price, currency):
    first = next(iter(records.values()))["gpu"]
    workload = matrix["workload"]
    lines = [
        "# vLLM benchmarks on a single card",
        "",
        f"Card: {first['name']}, driver {first['driver']}, vLLM {matrix['vllm']}.",
        f"Card price per hour (set, not measured): {hour_price} {currency}.",
        f"Requests per case: {workload['num_prompts']}, output {workload['output_len']} tokens, single run.",
        "",
    ]
    lines += [f"- `{name}`: {m['repo']}@{m['revision']}" for name, m in matrix["models"].items()]
    header = (
        "Value", "TTFT mean, ms", "TTFT p95, ms", "TPOT mean, ms", "Output tok/s", "Total tok/s",
        "GPU memory, MiB", "Weights, GiB", "KV cache, GiB",
        f"1M output, {currency}", f"1M total, {currency}",
    )
    for axis in matrix["axes"]:
        lines += ["", f"## {axis['title']}", ""]
        fixed = {**matrix["baseline"], **axis.get("fixed", {})}
        del fixed[axis["param"]]
        lines += ["Fixed: " + ", ".join(f"{k}={label(v)}" for k, v in fixed.items()) + ".", ""]
        lines.append("| " + " | ".join(header) + " |")
        lines.append("|" + " --- |" * len(header))
        for case in cases(matrix):
            if case["axis"] != axis["name"]:
                continue
            record = records[case["id"]]
            gpu, bench = record["gpu"], record["bench"]
            row = (
                label(case[axis["param"]]),
                f"{bench['mean_ttft_ms']:.0f}",
                f"{bench['p95_ttft_ms']:.0f}",
                f"{bench['mean_tpot_ms']:.1f}",
                f"{bench['output_throughput']:.1f}",
                f"{bench['total_token_throughput']:.1f}",
                f"{gpu['memory_used_mib']:.0f}",
                f"{gpu['weights_gib']:.2f}",
                f"{gpu['kv_cache_gib']:.2f}",
                f"{price_per_million(bench['output_throughput'], hour_price):.3f}",
                f"{price_per_million(bench['total_token_throughput'], hour_price):.3f}",
            )
            lines.append("| " + " | ".join(row) + " |")
    lines += [
        "",
        "## How to read",
        "",
        "- vLLM preallocates GPU memory per `gpu_memory_utilization`, so quantization shows in weights and KV cache.",
        "- \"Total tok/s\" counts input and output tokens, including inputs taken from the prefix cache.",
        "- The price assumes the card is continuously loaded with the same workload.",
        "- T4 numbers show the direction of parameter effects, not the speed of another card.",
    ]
    return "\n".join(lines) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--results", required=True)
    parser.add_argument("--hour-price", type=float, required=True)
    parser.add_argument("--currency", default="USD")
    args = parser.parse_args(argv)
    matrix = load_matrix()
    try:
        records = load_records(matrix, args.results)
        print(render(matrix, records, args.hour_price, args.currency), end="")
    except ResultError as error:
        print(f"Report was not generated: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
