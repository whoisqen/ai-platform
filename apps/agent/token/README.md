# agent-token

Issues the GitHub token of the coding agent (007 T039, US5): a GitHub App installation token, valid for one hour, for one repository, with `contents: write` only (GitHub adds `metadata: read`).

```sh
GITHUB_APP_ID=<id> GITHUB_APP_PRIVATE_KEY_FILE=<pem> go -C apps/agent/token run . -repo owner/name -out /run/agent/github-token
```

`GITHUB_API_URL` overrides the API address (HTTPS, or HTTP on loopback). The token is written to `-out` with mode 0600 and is never printed. A reply that names another repository, more or unnamed permissions or a longer life is revoked and nothing is written.

The private key can mint tokens for every installation of the App, so this program belongs outside the agent container, and only the token file goes in.

`contents: write` covers every branch: limiting the agent to the branch of its task needs a branch ruleset on GitHub.

Not built: the GitHub App itself, the storage of its key, and the wiring into the agent container. Not verified against GitHub. `make test-agent-token` runs the tests against a fake API.
