// Stops a session that repeats itself, keeps failing the same way or changes nothing for 30 minutes.
import { execFileSync } from "node:child_process";
import { createHash } from "node:crypto";
import { lstatSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { Guard } from "./guard.ts";

// Larger untracked files are compared by size and time only.
const MAX_HASHED = 1 << 20;

type Call = { tool: string; sessionID: string; callID: string };

function git(cwd: string, ...args: string[]): string {
  try {
    return execFileSync("git", ["-C", cwd, ...args], { encoding: "utf8", stdio: ["ignore", "pipe", "ignore"], maxBuffer: 64 << 20 });
  } catch {
    return "";
  }
}

// The content of every worktree, since subagents change their own; without Git, edits are counted.
function fingerprint(directory: string): string {
  const hash = createHash("sha256");
  const trees = [...git(directory, "worktree", "list", "--porcelain").matchAll(/^worktree (.+)$/gm)].map((m) => m[1]);
  for (const tree of trees) {
    hash.update(tree + git(tree, "rev-parse", "HEAD") + git(tree, "diff", "HEAD"));
    for (const file of git(tree, "ls-files", "--others", "--exclude-standard", "-z").split("\0").filter(Boolean)) {
      try {
        const info = lstatSync(join(tree, file));
        hash.update(file + "\0" + info.size);
        hash.update(info.isFile() && info.size <= MAX_HASHED ? readFileSync(join(tree, file)) : String(info.mtimeMs));
      } catch {
        hash.update(file);
      }
    }
  }
  return hash.digest("hex");
}

export const LoopGuard = async ({ directory }: { directory: string }) => {
  const sessions = new Map<string, Guard>();
  // Calls that run now, with the arguments and state they started with.
  const running = new Map<string, { sessionID: string; tool: string; args: any; state: string }>();
  let edits = 0;

  const guard = (sessionID: string) => {
    let found = sessions.get(sessionID);
    if (!found) sessions.set(sessionID, (found = new Guard()));
    return found;
  };
  const state = () => fingerprint(directory) + edits;

  const finish = (callID: string, output: string, failed: boolean): string | undefined => {
    const call = running.get(callID);
    if (!call) return undefined;
    running.delete(callID);
    // Outside a Git repository only the edit tools show that something changed.
    if (!failed && ["edit", "write", "apply_patch", "patch"].includes(call.tool) && !git(directory, "rev-parse", "HEAD")) edits++;
    return guard(call.sessionID).after({ ...call, at: Date.now() }, { output, failed });
  };

  return {
    "chat.message": async (input: { sessionID: string }) => guard(input.sessionID).human(),
    "tool.execute.before": async (input: Call, output: { args: any }) => {
      const call = { sessionID: input.sessionID, tool: input.tool, args: output.args, state: state() };
      const reason = guard(input.sessionID).before({ ...call, at: Date.now() });
      // "denied" makes the action log record the call as denied.
      if (reason) throw new Error(`loop-guard denied this call: ${reason}`);
      running.set(input.callID, call);
    },
    "tool.execute.after": async (input: Call, output: { output?: unknown; metadata?: any }) => {
      // MCP tools answer with content parts instead of a text.
      const text = typeof output.output === "string" ? output.output : JSON.stringify((output as any).content ?? "");
      const exit = output.metadata?.exit;
      const note = finish(input.callID, text, typeof exit === "number" && exit !== 0);
      if (note && typeof output.output === "string") output.output += `\n\nloop-guard: ${note}`;
    },
    event: async ({ event }: { event: { type: string; properties: any } }) => {
      const part = event.type === "message.part.updated" ? event.properties.part : undefined;
      if (part?.type === "tool" && part.state.status === "error") finish(part.callID, String(part.state.error), true);
    },
  };
};
