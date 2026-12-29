#!/usr/bin/env python3
"""Runs a judge over the labelled answers and reports agreement per criterion. No network code."""

import argparse
import importlib
import json
import pathlib
import sys

import judge

HERE = pathlib.Path(__file__).resolve().parent
ANSWERS = HERE / "calibration" / "answers.json"
DEMO = HERE.parents[1] / "images" / "demo-data"


def load(path):
    return json.loads(pathlib.Path(path).read_text(encoding="utf-8"))


def cases():
    """Returns {question id of a set: question, reference, rule, role} for questions with search."""
    demo = {q["id"]: q for q in load(DEMO / "questions" / "questions.json")}
    found = {}
    for path in sorted((HERE / "sets").glob("*-knowledge.json")):
        data = load(path)
        for q in data["questions"]:
            source = demo[q["ref"]]
            found[q["id"]] = {"question": source["question"], "reference": source["answer"], "rule": q["rule"], "role": data["role"]}
    return found


def calibrate(data, ask, questions):
    """Returns ({criterion: agreed count}, {criterion: ids that differ}); JudgeError stops the run."""
    differ = {c: [] for c in judge.CRITERIA}
    for entry in data["entries"]:
        case = questions[entry["question_id"]]
        verdict = judge.verdicts(ask, case["question"], case["reference"], entry["passages"], entry["answer"])
        for criterion in judge.CRITERIA:
            if verdict[criterion] != (entry["labels"][criterion] == "yes"):
                differ[criterion].append(entry["id"])
    total = len(data["entries"])
    return {c: total - len(ids) for c, ids in differ.items()}, differ


def report(data, agreed, differ, identity, measured):
    """Text with counts and answer ids only: no answers, passages or judge replies."""
    total = len(data["entries"])
    lines = [] if measured else ["SIMULATED JUDGE: checks the script, not a measurement of any model."]
    lines += [
        f"Judge: {identity['model']}, version {identity['version']}, prompt {identity['prompt_version']}",
        f"Answers: {total}, labelled by: {data['labeler']}",
    ]
    for criterion in judge.CRITERIA:
        lines.append(f"{criterion}: {agreed[criterion]}/{total} ({100 * agreed[criterion] / total:.1f}%)")
        if differ[criterion]:
            lines.append(f"  differs: {', '.join(differ[criterion])}")
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    choice = parser.add_mutually_exclusive_group(required=True)
    choice.add_argument("--judge", metavar="MODULE:FUNCTION", help="importable ask(messages) -> reply text, at temperature 0")
    choice.add_argument("--simulated", action="store_true", help="answer yes to everything, to try the script")
    parser.add_argument("--model", help="name of the judge behind --judge, required with it")
    parser.add_argument("--version", help="version of that judge, required with --judge")
    args = parser.parse_args()
    named = (args.model, args.version)
    if args.judge and not all(named):
        parser.error("--judge needs --model and --version")
    if args.simulated and any(named):
        parser.error("--model and --version describe --judge, not the simulated judge")

    if args.simulated:
        ask, identity = judge.simulated(), judge.identity("simulated-judge", "1")
    else:
        module, _, name = args.judge.partition(":")
        ask = getattr(importlib.import_module(module), name)
        identity = judge.identity(args.model, args.version)

    data = load(ANSWERS)
    try:
        agreed, differ = calibrate(data, ask, cases())
    except judge.JudgeError as error:
        print(f"Calibration did not run: {error}", file=sys.stderr)
        return 2
    print(report(data, agreed, differ, identity, measured=not args.simulated))
    return 0


if __name__ == "__main__":
    sys.exit(main())
