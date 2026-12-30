# agent

Coding agent of stage 007. Only the action log plugin exists so far; the container (T036) and the OpenCode setup (T037) are not done.

## plugins/action-log

Reports each tool call to the audit relay (`AUDIT_RELAY_URL`, default `http://127.0.0.1:8090`) with the user token from `AUDIT_TOKEN_FILE`. It sends only the tool, the path or command, the outcome, repository, commit and token count, and blocks changes and commands the relay does not accept. It has no storage credentials.

The hooks follow the types of `@opencode-ai/plugin` 1.19.6. Not verified against a running OpenCode: that hooks cover subagents, and how denials appear.

The container must make the plugin and its configuration read-only for the agent, run the relay separately, and allow the relay as the only audit address. See `apps/mcp-servers/README.md`.

## Tests

`python3 tests/agent/audit_test.py`; `AIP_CONTAINER=1` adds PostgreSQL in Docker, the collector and the archive job.
