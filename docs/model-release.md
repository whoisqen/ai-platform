# Model release

A new model, prompt or search setting reaches employees only after tests and a share of traffic. One release runs at a time.

## Path

| Step | What happens | Tool |
| --- | --- | --- |
| Pull request | simulated sets compare the base and the new version; the report is in the summary of the `models` check | `.github/workflows/models.yml` |
| Approval (prod) | a maintainer comments `/evaluate <full commit SHA>`; a new commit or an edit of the comment needs a new comment; forks are refused | `scripts/models/premerge.py` |
| Candidate (prod) | the cluster tests the candidate and posts the status `model-release/premerge` with a reason code | `platform/automation/model-tests/premerge.yaml` |
| Deploy | the new version is a separate release under another name, with share 0 | `apps/gateway/canary.yaml` |
| Start | `scripts/models/promote.sh 10`: 10% of conversations, previous replica held | pull request |
| Watch | errors or latency out of limits roll back, designed to take under two minutes (not measured); too little traffic extends the canary | `scripts/models/rollback.py` |
| Full rollout | `scripts/models/promote.sh 100` after a healthy working day | pull request |
| End | `scripts/models/promote.sh end` releases the previous replica | pull request |

Rollback: [runbooks/model-rollback.md](runbooks/model-rollback.md).

## Conversation routing

The gateway reads the `x-conversation-id` header. The share of 10% is the conversations whose ID ends in a byte below `0x1a` (26 of 256). Conversation IDs are random UUIDs, so that byte serves as the hash; the gateway cannot compute one without an extension. `apps/mcp-servers/internal/release` applies the same rule. A request without the header stays on the previous version until the share is 100.

## Admission rules

`policies/release/` limits what the release account may do: only the auto-sync switch of `model-canary`, and only the `model-tests` workflow. No application installs `policies/` yet (stage 002), so apply them before the release workflows run.

## Known limits

- With token checks on (prod), the canary route carries no cache salt, priority or reasoning limit, so the chart refuses a share above 0 there.

- A conversation that is already open moves to the new version when the share becomes 10 (if it falls in the share) or 100. The requirement that a conversation never changes version (FR-004) holds only within one step.
- The chat sends `x-conversation-id` to the gateway and to the search server (not checked on a running chat); the prompt version is not switched per conversation.
- Gateway metrics per release are not scraped, so the rollback queries have no defaults.
- The command that deploys a candidate does not exist yet.
- The client of the assistant path (`tests/quality/assistant.py`) tests only a model change: a prompt or search change fails the run. It has never run against a real model, search deployment or cluster.
- How the client's role tokens are issued is not decided. In prod the gateway also refuses a candidate model name that `apps/gateway/auth.yaml` does not list.
- The network policy of the test job has no egress rule for a judge endpoint, so the judge is not reachable from the cluster yet.
- Argo Workflows is not installed by the repository yet (stage 006).
- Nothing here has run on a live cluster or with a real model.
