#!/usr/bin/env python3
"""Fairness, queueing, isolation and first-token scenarios against a running gateway; settings are in README.md."""

import http.client
import json
import math
import os
import statistics
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import NamedTuple

OPEN_GROUPS = ("support", "sales", "product", "marketing")
CLOSED_GROUPS = ("hr", "accounting", "management")
# routes only developers may call, and the model each group calls otherwise (apps/gateway/auth.yaml)
CODING_ROUTES = ("code", "reasoning")
FIRST_TOKEN_LIMIT = 1.5  # 005 SC-010


class Answer(NamedTuple):
    status: int
    complete: bool
    model: str
    started: float
    first_token: float
    ended: float


def setting(name, fallback):
    return float(os.environ.get(name) or fallback)


def token(group):
    return os.environ.get(f"TOKEN_{group.upper()}")


def send(model, group, max_tokens):
    """One streamed chat completion; status 0 is no answer at all."""
    headers = {"Content-Type": "application/json"}
    if token(group):
        headers["Authorization"] = f"Bearer {token(group)}"
    body = json.dumps({"model": model, "stream": True, "max_tokens": int(max_tokens),
                       "messages": [{"role": "user", "content": "Count to one hundred."}]}).encode()
    url = os.environ["BASE_URL"].rstrip("/") + "/chat/completions"
    request = urllib.request.Request(url, data=body, headers=headers)
    status, complete, answered, first = 0, False, "", 0.0
    started = time.monotonic()
    try:
        with urllib.request.urlopen(request, timeout=setting("TIMEOUT", 900)) as response:
            status = response.status
            for line in response:
                if not line.startswith(b"data:"):
                    continue
                data = line[5:].strip()
                if data == b"[DONE]":
                    complete = True
                    continue
                chunk = json.loads(data)
                answered = chunk.get("model") or answered
                for choice in chunk.get("choices") or []:
                    delta = choice.get("delta") or {}
                    if not first and any(delta.get(k) for k in ("content", "reasoning_content", "reasoning")):
                        first = time.monotonic()
    except urllib.error.HTTPError as error:
        status = error.code
    except (OSError, ValueError, http.client.HTTPException):
        pass
    return Answer(status, status == 200 and complete, answered, started, first, time.monotonic())


class Batch:
    """Requests sent at the same moment in the background."""

    def __init__(self, requests):
        self.answers = [Answer(0, False, "", 0.0, 0.0, 0.0)] * len(requests)
        self.threads = [threading.Thread(target=self._one, args=(i, r), daemon=True) for i, r in enumerate(requests)]
        for thread in self.threads:
            thread.start()

    def _one(self, index, request):
        self.answers[index] = send(*request)

    def running(self):
        return any(thread.is_alive() for thread in self.threads)

    def wait(self):
        for thread in self.threads:
            thread.join()
        return self.answers


def metric(query):
    """The value of one Prometheus series, or None when there is none."""
    base = os.environ.get("PROMETHEUS_URL")
    if not base:
        return None
    url = f"{base.rstrip('/')}/api/v1/query?query={urllib.parse.quote(query)}"
    try:
        with urllib.request.urlopen(url, timeout=30) as response:
            result = json.load(response)["data"]["result"]
        return float(result[0]["value"][1]) if len(result) == 1 else None
    except (OSError, ValueError, KeyError):
        return None


def server_metric(name):
    return metric(f'sum(vllm:{name}{{model_name="{os.environ.get("DEPLOYMENT", "deepseek")}"}})')


def replicas():
    return metric(f'kube_deployment_spec_replicas{{namespace="{os.environ.get("NAMESPACE", "models")}",'
                  f'deployment="{os.environ.get("DEPLOYMENT", "deepseek")}"}}')


def percentile(values, share):
    ordered = sorted(values)
    return ordered[max(0, math.ceil(share * len(ordered)) - 1)]


class Report:
    def __init__(self):
        self.status = 0

    def check(self, ok, text):
        print(f"{'PASS' if ok else 'FAIL'} {text}")
        if not ok:
            self.status = 1

    def unverified(self, text):
        print(f"NOT VERIFIED {text}")
        self.status = self.status or 2

    def complete(self, answers, name):
        bad = [a.status for a in answers if not a.complete]
        self.check(not bad, f"{name}: {len(answers) - len(bad)}/{len(answers)} complete answers"
                   + (f", failed with status {sorted(set(bad))}" if bad else ""))


def require(*groups):
    missing = [f"TOKEN_{g.upper()}" for g in groups if not token(g)]
    if missing:
        raise SystemExit(f"FAIL: set {', '.join(missing)}; departments are told apart by their tokens")


def fairness(report):
    """005 US4.4, FR-009: one request of a department does not wait for the whole burst of another."""
    require("support", "sales")
    burst, model, size = int(setting("BURST", 100)), os.environ.get("MODEL_GENERAL", "general"), setting("MAX_TOKENS", 500)
    first = Batch([(model, "support", size)] * burst)
    time.sleep(setting("DELAY", 1))
    single = send(model, "sales", size)
    others = first.wait()
    report.complete(others, "burst of support")
    report.complete([single], "single request of sales")
    durations = [a.ended - a.started for a in others]
    if percentile(durations, 0.9) < 2.5 * min(durations):
        report.unverified("fairness: no queue formed, raise BURST above three times the slots of the pool")
        return
    late = sum(a.ended > single.ended for a in others)
    report.check(single.ended < percentile([a.ended for a in others], 0.9),
                 f"fairness: {late} of {burst} burst requests finished after the single one (more than 10% needed)")


def reasoning(report):
    """005 US5.9, FR-022: requests over the concurrency limit wait; run it without other load on DeepSeek."""
    require("developers")
    count, limit = int(setting("REASONING", 48)), int(setting("LIMIT", 32))
    if count <= limit:
        raise SystemExit("FAIL: REASONING must be above LIMIT")
    batch = Batch([("reasoning", "developers", setting("MAX_TOKENS", 2000))] * count)
    samples = []
    while batch.running():
        value = server_metric("num_requests_running")
        if value is not None:
            samples.append(value)
        time.sleep(setting("SAMPLE_SECONDS", 5))
    report.complete(batch.wait(), "reasoning")
    peak = max(samples, default=0)
    if peak > limit:
        report.check(False, f"reasoning limit: {peak:.0f} requests ran at once, the limit is {limit}")
    elif peak < limit:
        report.unverified(f"reasoning limit: at most {peak:.0f} running requests seen, the limit {limit} was not reached")
    else:
        report.check(True, f"reasoning limit: {count} requests, never more than {limit} running")


def priority(report):
    """005 US5.10: while requests wait, code is served before reasoning."""
    require("developers")
    slots, probes = int(setting("SLOTS", 128)), int(setting("PROBES", 16))
    fill = Batch([("code", "developers", setting("FILL_TOKENS", 4000))] * slots)
    deadline = time.monotonic() + setting("FILL_WAIT", 60)
    while (server_metric("num_requests_running") or 0) < slots:
        if time.monotonic() > deadline or not fill.running():
            report.unverified(f"priority: {slots} slots were never seen busy, set SLOTS and PROMETHEUS_URL")
            fill.wait()
            return
        time.sleep(setting("SAMPLE_SECONDS", 1))
    # reasoning goes first, so plain arrival order would serve it first
    waiting = Batch([("reasoning", "developers", setting("MAX_TOKENS", 500))] * probes)
    time.sleep(setting("DELAY", 0.2))
    code = Batch([("code", "developers", setting("MAX_TOKENS", 500))] * probes)
    queued = 0
    while waiting.running() or code.running():
        queued = max(queued, server_metric("num_requests_waiting") or 0)
        time.sleep(setting("SAMPLE_SECONDS", 1))
    report.complete(fill.wait(), "filler")
    slow, fast = waiting.wait(), code.wait()
    report.complete(slow + fast, "probes")
    if queued < probes:
        report.unverified(f"priority: at most {queued:.0f} requests waited, no queue to order")
        return
    behind = statistics.median(a.ended for a in slow) - statistics.median(a.ended for a in fast)
    report.check(behind > 0, f"priority: the median code answer finished {behind:.2f} s before the reasoning one")


def isolation(report):
    """005 FR-019 to FR-021: other departments never reach the coding model, also under developer load."""
    others = [g for g in OPEN_GROUPS + CLOSED_GROUPS if token(g)]
    require("developers", "support", "hr")
    count, size = int(setting("REQUESTS", 20)), setting("MAX_TOKENS", 100)
    general = os.environ.get("MODEL_GENERAL", "general")
    closed = os.environ.get("MODEL_CLOSED", "qwen-closed")

    before = replicas()
    refused = [(route, group, size) for group in others for route in CODING_ROUTES] * count
    refused += [(general, group, size) for group in others if group in CLOSED_GROUPS] * count
    answers = Batch(refused).wait()
    wrong = sorted({(r[0], r[1], a.status) for r, a in zip(refused, answers) if a.status != 403})
    report.check(not wrong, f"isolation: {len(refused)} forbidden requests answered 403" + (f", not {wrong}" if wrong else ""))
    time.sleep(setting("WAKE_SECONDS", 90))
    after = replicas()
    if before is None or after is None:
        report.unverified("isolation: no replica metric, so waking of the coding model was not checked")
    else:
        report.check(after <= before, f"isolation: replicas of the coding model {before:.0f} -> {after:.0f} after refused requests")

    developers = Batch([("code", "developers", size)] * int(setting("DEVELOPERS", count)))
    own = [(closed if g in CLOSED_GROUPS else general, g, size) for g in others] * count
    answers = Batch(own).wait()
    report.complete(developers.wait(), "developers on code")
    report.complete(answers, "other departments on their own models")
    leaked = sorted({r[1] for r, a in zip(own, answers) if "deepseek" in a.model.lower()})
    report.check(not leaked, "isolation: no answer to another department came from the coding model"
                 + (f", except for {leaked}" if leaked else ""))


def first_token(report):
    """005 SC-010: 95% of chat requests get the first token within 1.5 s; run it beside make test-load."""
    model, group = os.environ.get("MODEL_GENERAL", "general"), os.environ.get("FIRST_TOKEN_GROUP", "support")
    answers = []
    for _ in range(int(setting("SAMPLES", 100))):
        answers.append(send(model, group, setting("MAX_TOKENS", 500)))
        time.sleep(setting("INTERVAL", 5))
    report.complete(answers, "chat")
    delays = [a.first_token - a.started for a in answers if a.first_token]
    if not delays:
        report.check(False, "first token: no answer carried a token")
        return
    p95 = percentile(delays, 0.95)
    report.check(p95 <= FIRST_TOKEN_LIMIT, f"first token: p95 {p95:.2f} s, target {FIRST_TOKEN_LIMIT} s")


SCENARIOS = {"fairness": fairness, "reasoning": reasoning, "priority": priority, "isolation": isolation,
             "first-token": first_token}


def main(argv):
    if len(argv) != 2 or argv[1] not in SCENARIOS:
        print(f"usage: contention.py {'|'.join(SCENARIOS)}", file=sys.stderr)
        return 64
    if not os.environ.get("BASE_URL"):
        print("FAIL: BASE_URL is required, see tests/load/README.md", file=sys.stderr)
        return 64
    report = Report()
    SCENARIOS[argv[1]](report)
    return report.status


if __name__ == "__main__":
    sys.exit(main(sys.argv))
