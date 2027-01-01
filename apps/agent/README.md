# agent

Coding agent of stage 007: OpenCode in a container on the developer's computer.

## Container

`Dockerfile` builds OpenCode 1.19.6 on a pinned Node image. The kernel headers (`linux-libc-dev`) are removed because of critical CVEs with no fixed Node image yet, so C and C++ code cannot be compiled in the container. `container/compose.yaml` runs it with a read-only root, without capabilities and on a closed network, so the only ways out are:

- `proxy`: Envoy, which forwards only the `host:port` addresses given to `container/egress.py`;
- `relay`: the action log relay (`audit relay` from `apps/mcp-servers`), with its own queue volume and credential.

```sh
docker build -t agent:dev apps/agent
docker build -t mcp-servers:dev apps/mcp-servers
export AGENT_ALLOWED_HOSTS="gateway.example.test:443 sso.example.test:443"
python3 apps/agent/container/egress.py > .local/agent-proxy.json
export AGENT_IMAGE=agent:dev AGENT_RELAY_IMAGE=mcp-servers:dev AGENT_PROXY_CONFIG="$PWD/.local/agent-proxy.json"
# Once: a dedicated clone outside every Git work tree, owned by UID 1000 (see below).
export AGENT_WORKSPACE="$HOME/agent-clones/project"
python3 -I apps/agent/container/workspace.py create /path/to/working-clone "$AGENT_WORKSPACE"
sudo chown -R 1000:1000 "$AGENT_WORKSPACE"
# Set the other variables of the table below, then start:
python3 -I apps/agent/container/workspace.py up "$AGENT_WORKSPACE"
docker compose -f apps/agent/container/compose.yaml exec agent opencode
```

| Variable | Meaning |
| --- | --- |
| `AGENT_WORKSPACE` | Dedicated clone made by `workspace.py create`, mounted at `/workspace`; it must belong to UID 1000 |
| `AGENT_TOKEN_DIR` | Directory with the file `token`, the employee's access token; written by `container/login.py`; readable by UID 1000 |
| `AGENT_RELAY_TOKEN_DIR` | Directory with the file `token`, the relay's own credential; readable by UID 65532 |
| `AGENT_GATEWAY_URL` | Model gateway, ending in `/v1` |
| `AGENT_MCP_SEARCH_URL`, `AGENT_MCP_GRAPH_URL`, `AGENT_MCP_INFRA_URL` | MCP servers |
| `AGENT_OIDC_ISSUER`, `AGENT_OIDC_JWKS_URL` | Issuer that the relay checks the employee token against |
| `AGENT_COLLECTOR_URL` | Action log collector |
| `AGENT_GIT_NAME`, `AGENT_GIT_EMAIL` | Author of the agent's commits |

Every gateway, MCP and issuer address the agent uses must be in `AGENT_ALLOWED_HOSTS`. No Git host or package registry is in the example: the agent has no push credential until T039, and each added host is a place data can be sent to.

The closed network needs Docker 28 or newer (`gateway_mode_ipv4: isolated`).

### The dedicated clone

The agent works only in a clone made for it, never in the working clone of the developer.

- `workspace.py create <source> <directory>` refuses an existing directory, one inside a Git work tree and a source that may hold a credential, which the agent could read in `.git/config`: `<helper>::` syntax, a password in an `ssh` URL, and `@` or `?` in any other URL except `file`, percent-encoded ones included. It clones with `--no-local`, so no object file is shared with the source, and adds the marker `.git/agent-clone`, `.git/commondir` and an empty `.git/config.worktree`. The clone holds the commits of the source, not its uncommitted changes.
- `workspace.py up <directory>` checks the files of the clone without running Git in it, then runs `docker compose up -d`. It refuses a clone without the marker, with links in place of the checked files, or with another `commondir`. `compose.yaml` mounts the marker without creating it, so a plain `docker compose up` on an unmarked clone is meant to fail too.
- The marker is a guard against mistakes, not a security boundary.
- `chown` is not needed if your user has UID 1000. Other `docker compose` commands need the same exported variables, `AGENT_WORKSPACE` included.

**Do not run anything from the dedicated clone on the developer's computer without review, Git commands included: its `.git` is not trusted.** Do not open an IDE or an editor with Git integration on it. A file there, such as a `Makefile`, a script or the `exec` lines of `.git/rebase-merge/git-rebase-todo`, runs with your rights once you start the tool that reads it.

### Taking the agent's branches

Fetch from your working clone, never the other way round, then review before a checkout or a run. The fetch needs a Git with the May 2024 security fixes (2.45.1, 2.43.4 and the like, or a distribution backport): without them a command planted in the configuration of the dedicated clone can run during the fetch. `make test-agent` checks the Git of your computer for this.

```sh
git fetch --no-tags --no-recurse-submodules "$AGENT_WORKSPACE" agent/task:refs/remotes/agent/task
git log -p HEAD..agent/task
```

If the clone belongs to another user, Git refuses the fetch until you allow its `.git` directory: `git config --global --add safe.directory "$AGENT_WORKSPACE/.git"`. With Git 2.43.0 this entry did not allow `git status` inside the clone.

Tested with Git 2.43.0 (Ubuntu package 1:2.43.0-1ubuntu7.5): the fetch did not run a `core.fsmonitor`, an `uploadpack.packObjectsHook` or a lazy-fetch `remote.<name>.uploadpack` command planted in the configuration of the dedicated clone. Nothing else about fetching from an untrusted clone was tested.

### What the container does not protect against

- The agent can read the employee's access token, which OpenCode itself uses, and can send data to every allowed address.
- The agent writes every file of the dedicated clone except the read-only mounts `.git/hooks`, `.git/config`, `.git/config.worktree`, `.git/commondir` and `.git/agent-clone`, and it cannot rename `.git`. **A read-only mount of a file holds only until the host replaces that file**: `git config`, for one, renames a new file over `.git/config`, which detaches the mount, and the running agent can then write it.
- Git configuration of submodules, nested repositories and worktrees that the agent creates or changes is not protected, and `git status` runs commands named in a submodule's configuration.
- Linked worktrees created by the agent record container paths, so Git on the developer's computer sees them as missing. Their branches are usable.

## Sign-in and OpenCode setup

```sh
python3 apps/agent/container/login.py --issuer https://sso.example.test/realms/platform --token-dir .local/agent-token
```

Run it on the developer's computer and leave it running: it signs in through the browser (client `agent-api`, redirect `http://127.0.0.1:8765/callback`), rewrites the 15-minute access token and keeps the refresh token in memory only. `AGENT_TOKEN_DIR` is its `--token-dir`; UID 1000 must be able to enter it.

`config/opencode.json` and `config/AGENTS.md` are installed to `/etc/opencode`, which overrides every other OpenCode setting. Configuration, plugins and `AGENTS.md` of the repository are not loaded.

- Models `code`, `reasoning` and `general` come from the gateway. `plugins/token-refresh` reads the current token for every model request.
- MCP servers `search`, `graph` and `infra` get the token read when OpenCode starts. **After 15 minutes their calls are refused until OpenCode is restarted.** `graph` and `infra` have no tools yet.
- `webfetch` and `websearch` are denied and `git push` asks. These rules are not a boundary: a shell command can do the same, and only the closed network and the read-only mounts stop it.
- Subagents work in `.worktrees/<task>` as `config/AGENTS.md` tells them. The `opencode-worktrees` plugin named in the plan is not installed: no package of that name exists on the npm registry.

## plugins/action-log

Reports each tool call to the audit relay (`AUDIT_RELAY_URL`, default `http://127.0.0.1:8090`) with the user token from `AUDIT_TOKEN_FILE`. It sends only the tool, the path or command, the outcome, repository, commit and token count, and blocks changes and commands the relay does not accept. It has no storage credentials. See `apps/mcp-servers/README.md`.

In the container the relay is a separate service: the agent reaches only its port, and its queue (`AGENT_AUDIT_QUEUE_MAX`, 1000) and credential are not mounted into the agent. While the collector is down, reads continue and changes and commands are queued and delivered later, or refused when the queue is full.

For tools of MCP servers the target is `environment/kind/service/name` or the argument that names the object, never a query. OpenCode reports token usage after the tools of a step ran, so a record counts the tokens of the finished steps and the first step shows 0. Words after a data flag such as `--data-binary` are removed from a command, so a destination written after it is not in the log.

## plugins/loop-guard

Stops a session that is stuck. A message of the employee resets it.

| Stuck when | Effect |
| --- | --- |
| The same call gives the same result three times on the same workspace content (last 20 calls) | Advice on the third result, the next such call is refused |
| The same command fails three times in a row with the same error (times and numbers ignored) | Advice to commit and ask, the command is refused |
| No file in any worktree has changed for 30 minutes | Every call is refused until the employee writes |

The 30-minute rule also stops a long read-only investigation; answer the agent to let it continue. The rules are tested on generated logs, not on recorded sessions of a real model.

## Tests

- `make test-agent`: loop guard (Node) and offline safety checks; `AIP_CONTAINER=1` also builds both images and runs the container in Docker. `AGENT_IMAGE` and `AGENT_RELAY_IMAGE` skip the builds.
- `make test-agent-audit`: the action log.
