#!/usr/bin/env python3
"""Runs every question set against one version and writes the result file that scripts/models/compare.py reads."""

import argparse
import datetime
import importlib
import json
import math
import pathlib
import sys

import grading
import judge
import retrieval

HERE = pathlib.Path(__file__).resolve().parent


def load_sets():
    return [json.loads(p.read_text(encoding="utf-8")) for p in sorted((HERE / "sets").glob("*.json"))]


def text_of(question, known):
    return known[question["ref"]]["question"] if "ref" in question else question["prompt"]


def scripted(sets, overrides, latency_ms=800):
    """A simulated assistant: the first good example of each question unless overridden."""
    answers = {q["id"]: q["good"][0] for data in sets for q in data["questions"]} | overrides
    expected = {question_id: document for (_, question_id), document in retrieval.expected(sets).items()}

    def client(role, question_id, prompt, search):
        sources = [expected[question_id]] if question_id in expected else []
        return answers[question_id], sources, list(sources), latency_ms

    return client


def build(sets, client, ask, judge_identity, slo, meta):
    """client(role, question id, prompt, search) returns (answer, sources, passages, latency in ms)."""
    known, quality, failures, found, latencies = retrieval.questions(), [], [], {}, []
    for data in sets:
        passed = 0
        for question in data["questions"]:
            text = text_of(question, known)
            # Only knowledge questions go through search (FR-007).
            search = "ref" in question
            prompt = f"{data['instruction']}\n\n{text}"
            answer, sources, passages, latency = client(data["role"], question["id"], prompt, search)
            latencies.append(latency)
            found[question["id"]] = sources
            reference = known[question["ref"]]["answer"] if search else None
            ok, reason = judge.assess(question["rule"], answer, ask, text, reference, passages if search else None)
            passed += ok
            if not ok:
                failures.append({"question_id": question["id"], "role": data["role"], "reason": reason})
        total = len(data["questions"])
        quality.append({"role": data["role"], "set": data["set"], "questions": total, "score_percent": round(100 * passed / total, 2)})
    p95 = sorted(latencies)[math.ceil(0.95 * len(latencies)) - 1]
    return {
        "schema_version": 2,
        **meta,
        "judge": judge_identity,
        "thresholds": {"max_quality_drop_pp": 2, "max_set_quality_drop_pp": 5},
        "quality": quality,
        "failures": failures,
        "retrieval": retrieval.evaluate(sets, found),
        "latency": [{"metric": metric, "value_ms": p95, "slo_ms": limit} for metric, limit in slo.items()],
    }


def function(name):
    module, _, attribute = name.partition(":")
    return getattr(importlib.import_module(module), attribute)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--fixture", help="simulated version: a file like tests/release/fixtures/current.json")
    source.add_argument("--client", help="module:function of the assistant client")
    parser.add_argument("--judge", help="module:function ask(messages) -> reply; required with --client")
    parser.add_argument("--judge-model", default="simulated-judge")
    parser.add_argument("--judge-version", default="1")
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--change", choices=("model", "prompt", "search"))
    for name in ("model", "prompt", "index"):
        parser.add_argument(f"--{name}-version")
    parser.add_argument("--slo-ms", type=float, help="latency limit; required with --client")
    args = parser.parse_args()
    sets = load_sets()
    if args.fixture:
        fixture = json.loads(pathlib.Path(args.fixture).read_text(encoding="utf-8"))
        latency = fixture["latency"][0]
        client = scripted(sets, fixture["answers"], latency["value_ms"])
        ask, slo = judge.simulated(), {latency["metric"]: latency["slo_ms"]}
        change, versions = fixture["change"], fixture["versions"]
    else:
        needed = ("judge", "change", "model_version", "prompt_version", "index_version", "slo_ms")
        missing = [n for n in needed if not getattr(args, n)]
        if missing or args.judge_model == "simulated-judge":
            parser.error(f"--client needs a real judge and {', '.join(needed)}")
        client, ask, slo = function(args.client), function(args.judge), {"response-p95": args.slo_ms}
        change = args.change
        versions = {n: getattr(args, f"{n}_version") for n in ("model", "prompt", "index")}
    meta = {
        "run_id": args.run_id,
        "finished_at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "change": change,
        "versions": versions,
    }
    result = build(sets, client, ask, judge.identity(args.judge_model, args.judge_version), slo, meta)
    json.dump(result, sys.stdout, indent=2)
    print()


if __name__ == "__main__":
    main()
