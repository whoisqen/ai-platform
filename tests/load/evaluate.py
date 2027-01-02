"""Prints the workday results and checks what k6 thresholds cannot: chat latency P3 against P2 (009 US1.2)."""

import json
import re
import sys

LIMIT = 1.10
# 95% of answers from the knowledge base (007 SC-009), in ms
KNOWLEDGE_LIMIT = 10000


def report(data):
    """Returns the report lines and whether a criterion failed."""
    metrics, load = data["metrics"], data["load"]
    lines, failed = [], False
    for name, metric in sorted(metrics.items()):
        for expression, result in metric.get("thresholds", {}).items():
            if not result["ok"]:
                lines.append(f"FAIL threshold {name}: {expression}")
                failed = True
        match = re.fullmatch(r"load_errors\{phase:(\w+),flow:(\w+)\}", name)
        if match:
            phase, flow = match.groups()
            count = metrics.get(f"load_requests{{phase:{phase},flow:{flow}}}", {}).get("values", {}).get("count", 0)
            lines.append(f"{phase} {flow}: requests {count}, errors {metric['values']['rate']:.2%}")
    for label, name in (("duration", "chat_duration"), ("first byte", "chat_first_byte")):
        base = metrics.get(f"{name}{{phase:P2}}", {}).get("values", {}).get("p(95)")
        mixed = metrics.get(f"{name}{{phase:P3}}", {}).get("values", {}).get("p(95)")
        if not base or not mixed:
            lines.append(f"NOT VERIFIED F5 chat latency ({label}): needs chat answers in P2 and P3")
            failed = failed or {"P2", "P3"} <= set(load["phases"])
            continue
        over = mixed > base * LIMIT
        failed = failed or over
        verdict = "FAIL" if over else "PASS"
        lines.append(f"{verdict} F5 chat latency ({label}) p95: {base:.0f} ms -> {mixed:.0f} ms, x{mixed / base:.2f}")
    if load["models"]["agent"] == load["models"]["chat"]:
        lines.append("NOT VERIFIED F5: agent and chat use one model, so agents do not occupy their own pool")
    if load["inlineOnly"]:
        lines.append("NOT VERIFIED FR-001: INLINE_ONLY skipped search_docs calls and file uploads")
    if load["timeScale"] != 1 or load["promptScale"] != 1:
        lines.append(f"scaled run: time x{load['timeScale']}, prompt sizes x{load['promptScale']}")
    return lines, failed


def knowledge(data):
    """The knowledge answer target, enforced only for a run that asked for it with SLO=1."""
    enforced = data["load"].get("slo")
    lines, failed = [], False
    for phase in ("P2", "P3", "P4"):
        if phase not in data["load"]["phases"]:
            continue
        p95 = data["metrics"].get(f"knowledge_duration{{phase:{phase}}}", {}).get("values", {}).get("p(95)")
        if not p95:
            lines.append(f"NOT VERIFIED F7 knowledge answers in {phase}: none were measured")
            failed = failed or bool(enforced)
        elif not enforced:
            lines.append(f"NOT VERIFIED F7 knowledge answers in {phase}: p95 {p95:.0f} ms, target applies with SLO=1")
        else:
            over = p95 > KNOWLEDGE_LIMIT
            failed = failed or over
            lines.append(f"{'FAIL' if over else 'PASS'} F7 knowledge answers in {phase}: p95 {p95:.0f} ms")
    lines.append("NOT VERIFIED F6 first token: measured by `make test-contention SCENARIO=first-token` beside this load")
    return lines, failed


def main(path):
    try:
        with open(path, encoding="utf-8") as source:
            data = json.load(source)
        lines, failed = report(data)
        targets, missed = knowledge(data)
        lines, failed = lines + targets, failed or missed
    except (OSError, ValueError, KeyError) as error:
        print(f"FAIL: no usable summary in {path}: {error}")
        return 1
    print("\n".join(lines))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
