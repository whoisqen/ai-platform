# Agent access

`role.yaml` is the Kubernetes `ClusterRole` `agent-read` for the coding agent (007 T033, US5): get, list and watch on workload state, pod logs and events.

It does not grant `secrets`, `configmaps`, `nodes/proxy`, `pods/exec`, `pods/attach`, `pods/portforward`, any proxy subresource, token creation, impersonation or any write. ConfigMaps are left out because they may carry environment values, and reading state does not need them.

## Not built yet

- No `ClusterRoleBinding` or service account: the Kubernetes MCP server that would use the role (007 T034) does not exist, so the role is bound to nobody.
- Pod logs and pod specs (environment variables set as plain values) may contain sensitive data. Masking before the agent sees it (007 T035) does not exist.
- No Argo CD application installs the role in any profile.

## Verification

`make test-agent-access` checks the manifest against an allowlist. Behaviour in a live cluster (007 T031) is not verified.
