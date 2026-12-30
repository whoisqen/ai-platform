// The access token lives 15 minutes; every model request reads the current one from the mounted file.
import { readFileSync } from "node:fs";

export const TokenRefresh = async () => ({
  "chat.headers": async (_input: unknown, output: { headers: Record<string, string> }) => {
    const token = readFileSync(process.env.AUDIT_TOKEN_FILE ?? "/run/agent/token", "utf8").trim();
    output.headers["Authorization"] = `Bearer ${token}`;
  },
});
