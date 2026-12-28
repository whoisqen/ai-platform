#!/usr/bin/env python3
"""Матриця замірів, формат результатів і звіт поверх `vllm bench serve`."""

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
        require(record["case"] == name, "запис іншого випадку")
        require(record["vllm"] == matrix["vllm"], "інша версія vLLM")
        require(record["revision"] == matrix["models"][case["model"]]["revision"], "інша ревізія моделі")
        require(record["config"] == {key: case[key] for key in PARAMS}, "параметри не з матриці")
        require(gpu["name"] and gpu["driver"], "немає назви картки чи драйвера")
        for key in GPU_NUMBERS:
            require(is_number(gpu[key]) and gpu[key] > 0, f"gpu.{key} має бути додатним числом")
        for key in BENCH_POSITIVE:
            require(is_number(bench[key]) and bench[key] > 0, f"bench.{key} має бути додатним числом")
        require(bench["failed"] == 0, "є невдалі запити")
        require(bench["completed"] == matrix["workload"]["num_prompts"], "виконано не всі запити")
        require(bench["max_concurrency"] == case["concurrency"], "інша паралельність")
        if case["prefix_cache"]:
            require(cache["hits"] > 0, "кеш увімкнено, але влучань немає")
        else:
            require(cache["hits"] == 0, "кеш вимкнено, але є влучання")
    except (KeyError, TypeError) as error:
        raise ResultError(f"{name}: немає поля або хибний тип: {error}") from error


def load_records(matrix, directory):
    records = {}
    for case in cases(matrix):
        path = pathlib.Path(directory, case["id"] + ".json")
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            raise ResultError(f"{case['id']}: не прочитано результат: {error}") from error
        validate(matrix, case, record)
        records[case["id"]] = record
    return records


def price_per_million(tokens_per_second, hour_price):
    for value in (tokens_per_second, hour_price):
        if not is_number(value) or value <= 0:
            raise ResultError("швидкість і ціна години мають бути додатними числами")
    return hour_price / (tokens_per_second * 3600) * 1_000_000


def render(matrix, records, hour_price, currency):
    first = next(iter(records.values()))["gpu"]
    workload = matrix["workload"]
    lines = [
        "# Заміри vLLM на одній картці",
        "",
        f"Картка: {first['name']}, драйвер {first['driver']}, vLLM {matrix['vllm']}.",
        f"Ціна години картки (задана, не виміряна): {hour_price} {currency}.",
        f"Запитів на випадок: {workload['num_prompts']}, вихід {workload['output_len']} токенів, один прогін.",
        "",
    ]
    lines += [f"- `{name}`: {m['repo']}@{m['revision']}" for name, m in matrix["models"].items()]
    header = (
        "Значення", "TTFT сер., мс", "TTFT p95, мс", "TPOT сер., мс", "Вихідні ток/с", "Усі ток/с",
        "Пам'ять GPU, МіБ", "Ваги, ГіБ", "KV-кеш, ГіБ",
        f"1 млн вихідних, {currency}", f"1 млн усіх, {currency}",
    )
    for axis in matrix["axes"]:
        lines += ["", f"## {axis['title']}", ""]
        fixed = {**matrix["baseline"], **axis.get("fixed", {})}
        del fixed[axis["param"]]
        lines += ["Незмінні: " + ", ".join(f"{k}={label(v)}" for k, v in fixed.items()) + ".", ""]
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
        "## Як читати",
        "",
        "- Пам'ять GPU vLLM займає наперед за `gpu_memory_utilization`, тому квантизацію видно за вагами й KV-кешем.",
        "- «Усі ток/с» рахують вхідні й вихідні токени, зокрема вхідні, взяті з кешу префікса.",
        "- Ціна припускає безперервне завантаження картки таким самим навантаженням.",
        "- Числа з T4 показують напрямок впливу параметрів, а не швидкість іншої картки.",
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
        print(f"Звіт не складено: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
