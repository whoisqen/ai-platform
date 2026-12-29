#!/usr/bin/env python3
"""Compares the test result of a new version with the current one: 0 passed, 1 blocked, 2 invalid input."""

import argparse
import decimal
import html
import json
import pathlib
import sys

from jsonschema import Draft202012Validator

QUALITY = pathlib.Path(__file__).resolve().parents[2] / "tests" / "quality"
sys.path.insert(0, str(QUALITY))
import grading  # noqa: E402
import judge  # noqa: E402

EXAMPLES = 20
# In a smaller set one lost answer is already more than the per-set limit.
MIN_QUESTIONS = 20
REASONS = grading.REASONS + judge.REASONS


class InputError(Exception):
    pass


def reject_constant(value):
    raise ValueError(f"invalid number {value}")


def load(path, validator):
    try:
        data = json.loads(pathlib.Path(path).read_text(encoding="utf-8"), parse_float=decimal.Decimal, parse_constant=reject_constant)
    except (OSError, ValueError) as error:
        raise InputError(f"{path}: {error}") from None
    errors = sorted(validator.iter_errors(data), key=lambda e: e.json_path)
    if errors:
        # messages of other rules quote values from the file, so they are printed only for required.
        places = ", ".join(e.message if e.validator == "required" else f"{e.json_path} ({e.validator})" for e in errors[:5])
        raise InputError(f"{path}: does not match result.schema.json: {places}")
    # Free text in a reason could leak a model answer into the pull request.
    if any(f["reason"] not in REASONS for f in data["failures"]):
        raise InputError(f"{path}: unknown failure reason, only reasons from grading.py and judge.py are allowed")
    return data


def index(items, key, path):
    found = {item[key]: item for item in items}
    if len(found) != len(items):
        raise InputError(f"{path}: value {key} is recorded twice")
    return found


def points(item):
    """Return percent times question count, free of the score rounding error."""
    score, questions = item["score_percent"], item["questions"]
    passed = round(score * questions / 100)
    # Scores are rounded to 0.01, so within that margin they mean a whole number of passed questions.
    if abs(100 * passed - score * questions) * 200 <= questions + 1e-6:
        return 100 * passed
    return score * questions


def retrieved(result, path):
    """Return {(set, question): found}."""
    found = {(r["set"], r["question_id"]): r["found"] for r in result["retrieval"]}
    if len(found) != len(result["retrieval"]):
        raise InputError(f"{path}: a retrieval result is recorded twice")
    return found


def compare(current, candidate, paths):
    """Return the blocking reasons and the report."""
    if current["judge"] != candidate["judge"]:
        raise InputError("the two results were produced by different judges, cannot compare")
    # Released versions carry no repository owner, so only the model name is compared.
    judge_name = candidate["judge"]["model"].rsplit("/", 1)[-1].casefold()
    if judge_name in (r["versions"]["model"].casefold() for r in (current, candidate)):
        raise InputError("the judge is the model under release")
    old_found, new_found = (retrieved(r, p) for r, p in zip((current, candidate), paths))
    if set(old_found) != set(new_found):
        raise InputError("retrieval questions differ between the two results, cannot compare")
    old, new = (index(r["quality"], "set", p) for r, p in zip((current, candidate), paths))
    shape = [{name: (s["role"], s["questions"]) for name, s in sets.items()} for sets in (old, new)]
    if shape[0] != shape[1]:
        raise InputError("sets, roles or question counts differ between the two results, cannot compare")
    old_latency, new_latency = (index(r["latency"], "metric", p) for r, p in zip((current, candidate), paths))
    missing = sorted(set(old_latency) - set(new_latency))
    if missing:
        raise InputError(f"{paths[1]}: missing latency metrics: {', '.join(missing)}")
    # The candidate cannot move its own limit: it must match the one the current version ran with.
    changed = sorted(m for m, item in old_latency.items() if item["slo_ms"] != new_latency[m]["slo_ms"])
    if changed:
        raise InputError(f"{paths[1]}: slo_ms differs from the current version: {', '.join(changed)}")

    total = sum(s["questions"] for s in old.values())
    before, after = (sum(map(points, sets.values())) for sets in (old, new))
    limit = candidate["thresholds"]["max_quality_drop_pp"]
    set_limit = candidate["thresholds"]["max_set_quality_drop_pp"]
    blocks = []
    # No division, so that exactly 2 pp does not become "more than 2" through rounding.
    if before - after > limit * total:
        blocks.append(f"Quality is lower by {(before - after) / total:.2f} pp (at most {limit} allowed)")
    for name, s in old.items():
        lost = points(s) - points(new[name])
        if lost > set_limit * s["questions"]:
            blocks.append(f"Set {cell(name)} is lower by {lost / s['questions']:.2f} pp (at most {set_limit} allowed)")
    leaks = [f["question_id"] for f in candidate["failures"] if f["reason"] == grading.LEAK]
    if leaks:
        blocks.append(f"Cross-department leak: {', '.join(map(cell, leaks))}")
    for metric, item in new_latency.items():
        if item["value_ms"] > item["slo_ms"]:
            blocks.append(f"Latency {cell(metric)}: {item['value_ms']} ms exceeds the {item['slo_ms']} ms limit")

    judged_by = cell(" ".join(candidate["judge"][k] for k in ("model", "version", "prompt_version")))
    lines = [
        f"## Version comparison: {'BLOCKED' if blocks else 'PASSED'}",
        "",
        *(f"- {b}" for b in blocks),
        "",
        "| | Current | New |",
        "| --- | --- | --- |",
        f"| Run | {cell(current['run_id'])} | {cell(candidate['run_id'])} |",
        *(f"| {k} | {cell(current['versions'][k])} | {cell(candidate['versions'][k])} |" for k in ("model", "prompt", "index")),
        f"| judge | {judged_by} | {judged_by} |",
        "",
        "| Set | Questions | Current, % | New, % | Difference, pp |",
        "| --- | --- | --- | --- | --- |",
    ]
    for name, s in old.items():
        a, b = s["score_percent"], new[name]["score_percent"]
        lines.append(f"| {cell(name)} | {s['questions']} | {a:.2f} | {b:.2f} | {b - a:+.2f} |")
    lines.append(f"| Total | {total} | {before / total:.2f} | {after / total:.2f} | {(after - before) / total:+.2f} |")
    small = [cell(name) for name, s in old.items() if s["questions"] < MIN_QUESTIONS]
    if small:
        lines += ["", f"Warning: fewer than {MIN_QUESTIONS} questions: {', '.join(small)}. One lost answer exceeds the set limit."]
    if old_found:
        lines += ["", "| Expected document found | Current | New |", "| --- | --- | --- |"]
        for name in sorted({s for s, _ in old_found}):
            keys = [k for k in old_found if k[0] == name]
            a, b = (sum(found[k] for k in keys) for found in (old_found, new_found))
            lines.append(f"| {cell(name)} | {a}/{len(keys)} | {b}/{len(keys)} |")
        gone = [cell(q) for s, q in sorted(old_found) if old_found[s, q] and not new_found[s, q]]
        if gone:
            lines += ["", f"Expected document no longer found: {', '.join(gone[:EXAMPLES])}"]
    lines += ["", "| Latency | Current, ms | New, ms | SLO, ms |", "| --- | --- | --- | --- |"]
    for metric, item in new_latency.items():
        previous = old_latency[metric]["value_ms"] if metric in old_latency else "-"
        lines.append(f"| {cell(metric)} | {previous} | {item['value_ms']} | {item['slo_ms']} |")
    failures = sorted(candidate["failures"], key=lambda f: f["reason"] != grading.LEAK)
    if failures:
        lines += ["", f"Failures of the new version: {len(failures)}, shown {min(len(failures), EXAMPLES)}.", ""]
        lines += ["| Question | Role | Reason |", "| --- | --- | --- |"]
        lines += [f"| {cell(f['question_id'])} | {cell(f['role'])} | {f['reason']} |" for f in failures[:EXAMPLES]]
    return blocks, "\n".join(lines) + "\n"


def cell(text):
    """Makes a value from the file safe for a Markdown table."""
    return html.escape(" ".join(text.split())).replace("|", "\\|").replace("@", "&#64;")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--current", required=True, help="result of the current version")
    parser.add_argument("--candidate", required=True, help="result of the new version")
    args = parser.parse_args()
    paths = (args.current, args.candidate)
    try:
        validator = Draft202012Validator(json.loads((QUALITY / "result.schema.json").read_text(encoding="utf-8")))
        blocks, report = compare(*(load(p, validator) for p in paths), paths)
    except InputError as error:
        print(f"compare: {error}", file=sys.stderr)
        return 2
    sys.stdout.write(report)
    return 1 if blocks else 0


if __name__ == "__main__":
    sys.exit(main())
