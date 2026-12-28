#!/usr/bin/env python3
"""Порівнює результат тестів нової версії з поточною: 0 пройшло, 1 заблоковано, 2 некоректний вхід."""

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

EXAMPLES = 20


class InputError(Exception):
    pass


def reject_constant(value):
    raise ValueError(f"недопустиме число {value}")


def load(path, validator):
    try:
        data = json.loads(pathlib.Path(path).read_text(encoding="utf-8"), parse_float=decimal.Decimal, parse_constant=reject_constant)
    except (OSError, ValueError) as error:
        raise InputError(f"{path}: {error}") from None
    errors = sorted(validator.iter_errors(data), key=lambda e: e.json_path)
    if errors:
        # message інших правил цитує значення з файлу, тому виводиться лише для required.
        places = ", ".join(e.message if e.validator == "required" else f"{e.json_path} ({e.validator})" for e in errors[:5])
        raise InputError(f"{path}: не відповідає result.schema.json: {places}")
    # Довільний текст у причині міг би винести відповідь моделі в pull request.
    if any(f["reason"] not in grading.REASONS for f in data["failures"]):
        raise InputError(f"{path}: невідома причина помилки, дозволені лише причини з grading.py")
    return data


def index(items, key, path):
    found = {item[key]: item for item in items}
    if len(found) != len(items):
        raise InputError(f"{path}: значення {key} записано двічі")
    return found


def points(item):
    """Повертає відсоток, помножений на кількість питань, без похибки округлення оцінки."""
    score, questions = item["score_percent"], item["questions"]
    passed = round(score * questions / 100)
    # Оцінка округлена до 0,01, тож у цих межах вона означає цілу кількість пройдених питань.
    if abs(100 * passed - score * questions) * 200 <= questions:
        return 100 * passed
    return score * questions


def compare(current, candidate, paths):
    """Повертає причини блокування та звіт."""
    old, new = (index(r["quality"], "set", p) for r, p in zip((current, candidate), paths))
    shape = [{name: (s["role"], s["questions"]) for name, s in sets.items()} for sets in (old, new)]
    if shape[0] != shape[1]:
        raise InputError("набори, ролі або кількість питань у двох результатах різні, порівняти не можна")
    old_latency, new_latency = (index(r["latency"], "metric", p) for r, p in zip((current, candidate), paths))
    missing = sorted(set(old_latency) - set(new_latency))
    if missing:
        raise InputError(f"{paths[1]}: немає метрик затримки: {', '.join(missing)}")
    # Кандидат не може сам змінити межу: вона має збігатися з тією, з якою прогнано поточну версію.
    changed = sorted(m for m, item in old_latency.items() if item["slo_ms"] != new_latency[m]["slo_ms"])
    if changed:
        raise InputError(f"{paths[1]}: slo_ms відрізняється від поточної версії: {', '.join(changed)}")

    total = sum(s["questions"] for s in old.values())
    before, after = (sum(map(points, sets.values())) for sets in (old, new))
    limit = candidate["thresholds"]["max_quality_drop_pp"]
    blocks = []
    # Без ділення, щоб рівно 2 п.п. не стали «більше 2» через округлення.
    if before - after > limit * total:
        blocks.append(f"Якість нижча на {(before - after) / total:.2f} п.п. (дозволено не більше {limit})")
    leaks = [f["question_id"] for f in candidate["failures"] if f["reason"] == grading.LEAK]
    if leaks:
        blocks.append(f"Витік між відділами: {', '.join(map(cell, leaks))}")
    for metric, item in new_latency.items():
        if item["value_ms"] > item["slo_ms"]:
            blocks.append(f"Затримка {cell(metric)}: {item['value_ms']} мс за межі {item['slo_ms']} мс")

    lines = [
        f"## Порівняння версій: {'ЗАБЛОКОВАНО' if blocks else 'ПРОЙДЕНО'}",
        "",
        *(f"- {b}" for b in blocks),
        "",
        "| | Поточна | Нова |",
        "| --- | --- | --- |",
        f"| Прогін | {cell(current['run_id'])} | {cell(candidate['run_id'])} |",
        *(f"| {k} | {cell(current['versions'][k])} | {cell(candidate['versions'][k])} |" for k in ("model", "prompt", "index")),
        "",
        "| Набір | Питань | Поточна, % | Нова, % | Різниця, п.п. |",
        "| --- | --- | --- | --- | --- |",
    ]
    for name, s in old.items():
        a, b = s["score_percent"], new[name]["score_percent"]
        lines.append(f"| {cell(name)} | {s['questions']} | {a:.2f} | {b:.2f} | {b - a:+.2f} |")
    lines.append(f"| Разом | {total} | {before / total:.2f} | {after / total:.2f} | {(after - before) / total:+.2f} |")
    lines += ["", "| Затримка | Поточна, мс | Нова, мс | SLO, мс |", "| --- | --- | --- | --- |"]
    for metric, item in new_latency.items():
        previous = old_latency[metric]["value_ms"] if metric in old_latency else "-"
        lines.append(f"| {cell(metric)} | {previous} | {item['value_ms']} | {item['slo_ms']} |")
    failures = sorted(candidate["failures"], key=lambda f: f["reason"] != grading.LEAK)
    if failures:
        lines += ["", f"Помилки нової версії: {len(failures)}, показано {min(len(failures), EXAMPLES)}.", ""]
        lines += ["| Питання | Роль | Причина |", "| --- | --- | --- |"]
        lines += [f"| {cell(f['question_id'])} | {cell(f['role'])} | {f['reason']} |" for f in failures[:EXAMPLES]]
    return blocks, "\n".join(lines) + "\n"


def cell(text):
    """Робить значення з файлу безпечним для таблиці Markdown."""
    return html.escape(" ".join(text.split())).replace("|", "\\|").replace("@", "&#64;")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--current", required=True, help="результат поточної версії")
    parser.add_argument("--candidate", required=True, help="результат нової версії")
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
