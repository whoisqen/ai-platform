// Decides when an OpenCode session is stuck; no I/O, so that recorded logs can be replayed.
import { createHash } from "node:crypto";

// "state" identifies the content of the workspace, "at" is the time in milliseconds.
export type Action = { tool: string; args: Record<string, unknown>; state: string; at: number };
export type Result = { output: string; failed: boolean };

// The same action with the same result on the same content, this often among the last WINDOW actions.
const REPEATS = 3;
const WINDOW = 20;
// The same command failing with the same error, this often in a row.
const ERRORS = 3;
const STALL = 30 * 60_000;

const hash = (text: string) => createHash("sha256").update(text).digest("hex");

function sorted(value: unknown): unknown {
  if (Array.isArray(value)) return value.map(sorted);
  if (value === null || typeof value !== "object") return value;
  return Object.fromEntries(Object.entries(value).sort(([a], [b]) => (a < b ? -1 : 1)).map(([k, v]) => [k, sorted(v)]));
}

// The description is free text of the model and does not change what a call does.
function signature(action: Action): string {
  const { description: _, ...args } = action.args ?? {};
  return hash(JSON.stringify([action.tool, sorted(args)]));
}

// Times, durations and addresses differ between two runs of the same failure.
const normalized = (error: string) => error.toLowerCase().replace(/0x[0-9a-f]+|\d+/g, "0").replace(/\s+/g, " ").trim();

export class Guard {
  private recent: { key: string; output: string }[] = [];
  private errors = new Map<string, { error: string; count: number }>();
  private state: string | undefined;
  private changedAt: number | undefined;

  // A message of the employee: the agent has asked, and has an answer.
  human(): void {
    this.recent = [];
    this.errors.clear();
    this.changedAt = undefined;
  }

  private observe(action: Action): void {
    if (this.changedAt === undefined || action.state !== this.state) this.changedAt = action.at;
    this.state = action.state;
  }

  private results(key: string): number {
    const count = new Map<string, number>();
    for (const entry of this.recent) if (entry.key === key) count.set(entry.output, (count.get(entry.output) ?? 0) + 1);
    return Math.max(0, ...count.values());
  }

  // Why the action must not run, if it must not.
  before(action: Action): string | undefined {
    this.observe(action);
    if (action.at - this.changedAt! >= STALL) {
      return "no file has changed for 30 minutes. Say what was done and what is in the way, then ask the employee.";
    }
    const own = signature(action);
    if ((this.errors.get(own)?.count ?? 0) >= ERRORS) {
      return "this failed three times in a row with the same error. Commit what is done and ask the employee.";
    }
    if (this.results(own + action.state) >= REPEATS) {
      return "this ran three times with the same result and nothing changed. Change the approach or ask the employee.";
    }
    return undefined;
  }

  // Advice to add to the result, if the action was the third of its kind.
  after(action: Action, result: Result): string | undefined {
    const own = signature(action);
    // The state the action started from, so that going back and forth is seen as a repeat.
    const key = own + action.state;
    this.recent = [...this.recent, { key, output: hash(result.failed ? normalized(result.output) : result.output) }].slice(-WINDOW);
    const error = result.failed ? normalized(result.output) : "";
    // A failure without a message, such as a search that finds nothing, is not an error to count.
    if (error) {
      const last = this.errors.get(own);
      const count = last?.error === error ? last.count + 1 : 1;
      this.errors.set(own, { error, count });
      if (count >= ERRORS) return "the same error three times in a row. Save the work (commit it) and ask the employee.";
    } else {
      this.errors.delete(own);
    }
    return this.results(key) >= REPEATS ? "the same result three times. Do not repeat this: change the approach or ask the employee." : undefined;
  }
}
