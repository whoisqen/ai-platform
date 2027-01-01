// Reports agent actions to the audit relay; it masks, stores and queues nothing itself.
import { execFileSync } from "node:child_process";
import { readFileSync } from "node:fs";
import { basename } from "node:path";

// Tools that change nothing; the relay applies the same list.
const reads = new Set(["read", "glob", "grep", "list"]);

type Action = { tool: string; sessionID: string; target: string };

// Only these arguments leave the agent; contents, prompts and descriptions never do.
function targetOf(tool: string, args: any): string {
  const pick = (...names: string[]) => names.map((n) => args?.[n]).find((v) => typeof v === "string") ?? "";
  if (tool === "bash") return pick("command");
  if (tool === "read" || tool === "edit" || tool === "write") return pick("filePath");
  if (tool === "glob" || tool === "grep" || tool === "list") return pick("path");
  if (tool === "webfetch") return pick("url");
  if (tool === "task") return pick("subagent_type");
  if (tool === "apply_patch" || tool === "patch") {
    const files = pick("patchText").matchAll(/^\*\*\* (?:Add File|Update File|Delete File|Move to): (.+)$/gm);
    return [...files].map((m) => m[1]).join(",");
  }
  // MCP and other tools: only arguments that name the object.
  if (typeof args?.environment === "string") return ["environment", "kind", "service", "name"].map((n) => pick(n)).filter(Boolean).join("/");
  return pick("filePath", "path", "file", "url", "name", "resource", "id");
}

export const ActionLog = async ({ directory }: { directory: string }) => {
  const relay = process.env.AUDIT_RELAY_URL ?? "http://127.0.0.1:8090";
  const actions = new Map<string, Action>();
  const asked = new Map<string, string>();
  const usage = new Map<string, Map<string, number>>();

  const git = (...args: string[]) => {
    try {
      return execFileSync("git", ["-C", directory, ...args], { encoding: "utf8", stdio: ["ignore", "pipe", "ignore"] }).trim();
    } catch {
      return "";
    }
  };

  // True when the relay accepted the record.
  const report = async (callID: string, action: Action, outcome: string) => {
    try {
      const token = readFileSync(process.env.AUDIT_TOKEN_FILE ?? "", "utf8").trim();
      const answer = await fetch(`${relay}/v1/events`, {
        method: "POST",
        headers: { authorization: `Bearer ${token}`, "content-type": "application/json" },
        signal: AbortSignal.timeout(10_000),
        body: JSON.stringify({
          call_id: callID,
          session_id: action.sessionID,
          repository: git("remote", "get-url", "origin") || basename(directory),
          tool: action.tool,
          target: action.target,
          outcome,
          commit: git("rev-parse", "HEAD"),
          tokens: [...(usage.get(action.sessionID)?.values() ?? [])].reduce((a, b) => a + b, 0),
        }),
      });
      return answer.ok;
    } catch {
      return false;
    }
  };

  // One outcome per call, whichever of the hooks sees it first.
  const finish = async (callID: string, outcome: string) => {
    const action = actions.get(callID);
    if (!action) return;
    actions.delete(callID);
    if (!(await report(callID, action, outcome))) console.error(`action-log: outcome of ${callID} was not recorded`);
  };

  return {
    "tool.execute.before": async (input: { tool: string; sessionID: string; callID: string }, output: { args: any }) => {
      const action = { tool: input.tool, sessionID: input.sessionID, target: targetOf(input.tool, output.args) };
      actions.set(input.callID, action);
      if (!(await report(input.callID, action, "started")) && !reads.has(input.tool)) {
        actions.delete(input.callID);
        throw new Error("action log unavailable: changes and commands are blocked until the action can be recorded");
      }
    },
    "tool.execute.after": async (input: { callID: string }, output: { metadata?: any }) => {
      const exit = output.metadata?.exit;
      await finish(input.callID, typeof exit === "number" && exit !== 0 ? "failed" : "succeeded");
    },
    event: async ({ event }: { event: { type: string; properties: any } }) => {
      const p = event.properties;
      if (event.type === "message.updated" && p.info.role === "assistant" && p.info.tokens) {
        const t = p.info.tokens;
        const session = usage.get(p.info.sessionID) ?? new Map<string, number>();
        session.set(p.info.id, t.input + t.output + t.reasoning + (t.cache?.read ?? 0) + (t.cache?.write ?? 0));
        usage.set(p.info.sessionID, session);
      } else if (event.type === "permission.asked" && p.tool?.callID) {
        asked.set(p.id, p.tool.callID);
      } else if (event.type === "permission.updated" && p.callID) {
        asked.set(p.id, p.callID);
      } else if (event.type === "permission.replied") {
        const id = p.requestID ?? p.permissionID;
        if ((p.reply ?? p.response) === "reject" && asked.has(id)) await finish(asked.get(id)!, "denied");
        asked.delete(id);
      } else if (event.type === "message.part.updated" && p.part.type === "tool" && p.part.state.status === "error") {
        // A rule that forbids a tool only shows as an error; its text is read here and never sent.
        const denied = /permission|rejected|denied|prevents you/i.test(String(p.part.state.error));
        await finish(p.part.callID, denied ? "denied" : "failed");
      }
    },
  };
};
