// Loop guard: 20 generated loops must be stopped, at most 1 of 100 generated normal logs may be.
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";

import { Guard } from "../../apps/agent/plugins/loop-guard/guard.ts";
import { LoopGuard } from "../../apps/agent/plugins/loop-guard/index.ts";

type Step = { tool: string; args: Record<string, unknown>; output?: string; failed?: boolean; to?: string; minutes?: number };

// Replays a log; "to" is the workspace state after the action. Returns the index of the first stopped step.
function replay(steps: Step[]): number {
  const guard = new Guard();
  let state = "s0";
  let at = 0;
  for (const [index, step] of steps.entries()) {
    at += (step.minutes ?? 0.5) * 60_000;
    // after() gets the action as before() saw it, with the state it started from.
    const action = { tool: step.tool, args: step.args, state, at };
    if (guard.before(action)) return index;
    state = step.to ?? state;
    guard.after(action, { output: step.output ?? "ok", failed: step.failed ?? false });
  }
  return -1;
}

const bash = (command: string, more: Partial<Step> = {}): Step => ({ tool: "bash", args: { command }, ...more });
const read = (filePath: string, more: Partial<Step> = {}): Step => ({ tool: "read", args: { filePath }, output: `content of ${filePath}`, ...more });
const edit = (filePath: string, newString: string, to: string): Step => ({ tool: "edit", args: { filePath, oldString: "x", newString }, to });
const times = (n: number, make: (i: number) => Step[]) => Array.from({ length: n }, (_, i) => make(i)).flat();

// The index is the step that must be stopped at the latest.
function loops(): { name: string; steps: Step[]; by: number }[] {
  const repeated = [
    bash("ls -la"),
    read("src/main.go"),
    { tool: "grep", args: { pattern: "TODO", path: "src" } },
    { tool: "infra_state", args: { environment: "local", kind: "pod", name: "gateway" }, output: "Pending" },
    bash("curl -s http://service.example.test/health"),
  ].map((step, i) => ({ name: `identical ${i}`, steps: times(10, () => [step]), by: 3 }));
  // The "description" argument is free text of the model and does not make a call different.
  const reworded = { name: "reworded", steps: times(10, (i) => [bash("make build", { args: { command: "make build", description: `try ${i}` } })]), by: 3 };
  const oscillating = ["a.go", "b.ts", "c.py", "d.yaml", "e.md"].map((file) => ({
    name: `oscillating ${file}`,
    steps: times(8, () => [edit(file, "B", "with-B"), edit(file, "A", "s0")]),
    by: 8,
  }));
  const failing = ["go test ./...", "npm test", "pytest -q", "make test", "cargo test"].map((command) => ({
    name: `same error of ${command}`,
    steps: times(8, (i) => [
      edit("fix.go", `attempt ${i}`, `v${i}`),
      bash(command, { failed: true, output: `--- FAIL: TestSum (0.0${i}s)\n want 3 got 2\nat 2026-01-0${i + 1}T10:0${i}:00Z addr 0xc000${i}a` }),
    ]),
    by: 7,
  }));
  const stalled = [0, 1, 2, 3].map((n) => ({
    name: `no changes ${n}`,
    steps: times(60, (i) => [read(`pkg${n}/file${i}.go`, { minutes: 2 })]),
    by: 16,
  }));
  return [...repeated, reworded, ...oscillating, ...failing, ...stalled];
}

// Ordinary work: explore, edit, run tests that fail differently or twice at most, fix, commit.
function normal(seed: number): Step[] {
  let random = seed + 1;
  const pick = (n: number) => (random = (random * 48271) % 2147483647) % n;
  const steps: Step[] = [];
  let version = 0;
  const change = (file: string) => steps.push(edit(file, `change ${++version}`, `v${version}`));
  for (let part = 0; part < 3 + pick(4); part++) {
    const file = `src/part${part}.go`;
    for (let i = 0; i < 1 + pick(6); i++) steps.push(read(`src/lib${pick(40)}.go`, { minutes: 1 }));
    steps.push(read(file), bash("git status --porcelain", { output: `v${version}` }));
    // grep without a match exits 1 and prints nothing.
    for (let i = 0; i < pick(3); i++) steps.push(bash("grep -rn deprecated src", { failed: true, output: "" }));
    change(file);
    const failures = pick(5);
    for (let i = 0; i < failures; i++) {
      // The same error at most twice, then a different one.
      steps.push(bash("make test", { failed: true, output: `error ${part}: undefined symbol_${"abc"[i >> 1]}`, minutes: 3 }));
      steps.push(read(file));
      change(file);
    }
    steps.push(bash("make test", { output: "ok", minutes: 3 }), bash("git status --porcelain", { output: `v${version}` }));
    // Waiting for something twice is normal.
    if (pick(2)) steps.push(bash("kubectl get pods", { output: "Pending" }), bash("kubectl get pods", { output: "Pending" }), bash("kubectl get pods", { output: "Running" }));
    steps.push(bash(`git commit -am part${part}`, { to: `c${++version}` }));
  }
  return steps;
}

test("20 of 20 loops are interrupted in time", () => {
  const all = loops();
  assert.equal(all.length, 20);
  for (const loop of all) {
    const stopped = replay(loop.steps);
    assert.ok(stopped >= 0 && stopped <= loop.by, `${loop.name}: stopped at ${stopped}, want at most ${loop.by}`);
  }
});

test("at most 1 of 100 normal logs is interrupted", () => {
  const logs = Array.from({ length: 100 }, (_, i) => normal(i));
  assert.ok(logs.every((log) => log.length >= 8));
  const flagged = logs.flatMap((log, i) => (replay(log) >= 0 ? [i] : []));
  assert.ok(flagged.length <= 1, `false positives in logs ${flagged}`);
});

test("three equal results give advice, a message of the employee lifts the block", () => {
  const guard = new Guard();
  const action = { tool: "bash", args: { command: "ls" }, state: "s", at: 0 };
  const notes = [1, 2, 3].map(() => {
    assert.equal(guard.before(action), undefined);
    return guard.after(action, { output: "a", failed: false });
  });
  assert.deepEqual(notes.slice(0, 2), [undefined, undefined]);
  assert.match(notes[2]!, /change the approach or ask/);
  assert.match(guard.before(action)!, /three times/);
  guard.human();
  assert.equal(guard.before(action), undefined);
});

test("after three equal errors the agent is told to save the work and ask", () => {
  const guard = new Guard();
  const run = (state: string) => {
    const action = { tool: "bash", args: { command: "make test" }, state, at: 0 };
    assert.equal(guard.before(action), undefined);
    return guard.after(action, { output: "boom", failed: true });
  };
  run("a");
  run("b");
  assert.match(run("c")!, /save.*ask/i);
  assert.match(guard.before({ tool: "bash", args: { command: "make test" }, state: "d", at: 0 })!, /same error/);
  assert.equal(guard.before({ tool: "bash", args: { command: "git commit -am wip" }, state: "d", at: 0 }), undefined);
});

test("the plugin follows the worktrees of subagents and stops repeats", async (t) => {
  const repo = mkdtempSync(join(tmpdir(), "loop-"));
  t.after(() => rmSync(repo, { recursive: true, force: true }));
  const git = (...args: string[]) => execFileSync("git", ["-C", repo, "-c", "user.name=t", "-c", "user.email=t@example.test", ...args]);
  git("init", "-q");
  git("commit", "-q", "--allow-empty", "-m", "init");
  git("worktree", "add", "-q", ".worktrees/sub", "-b", "sub");

  const hooks = await LoopGuard({ directory: repo });
  let call = 0;
  const run = async (command: string, change?: string) => {
    const input = { tool: "bash", sessionID: "s1", callID: `c${call++}`, args: { command } };
    await hooks["tool.execute.before"](input, { args: input.args });
    if (change) writeFileSync(join(repo, ".worktrees/sub/file"), change);
    const output = { title: "", output: "same", metadata: { exit: 0 } };
    await hooks["tool.execute.after"](input, output);
    return output.output;
  };

  // Changes made only inside a worktree count as progress.
  for (const change of ["1", "2", "3", "4", "5"]) assert.equal(await run("make step", change), "same");
  await run("ls");
  await run("ls");
  assert.match(await run("ls"), /loop-guard: /);
  await assert.rejects(run("ls"), /loop-guard denied this call/);
  await hooks["chat.message"]({ sessionID: "s1" });
  await run("ls");

  // A tool that fails with an error reports through events, not through the after hook.
  for (let i = 0; i < 3; i++) {
    const input = { tool: "edit", sessionID: "s1", callID: `e${i}`, args: { filePath: "f", oldString: "a", newString: "b" } };
    await hooks["tool.execute.before"](input, { args: input.args });
    await hooks.event({ event: { type: "message.part.updated", properties: { part: { type: "tool", sessionID: "s1", callID: `e${i}`, state: { status: "error", error: "oldString not found" } } } } });
  }
  await assert.rejects(run("ls").then(() => hooks["tool.execute.before"]({ tool: "edit", sessionID: "s1", callID: "e9" }, { args: { filePath: "f", oldString: "a", newString: "b" } })), /loop-guard denied/);
});
