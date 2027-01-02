# Agent access

`role.yaml` is the Kubernetes `ClusterRole` `agent-read` for the coding agent (007 T033, US5): get, list and watch on workload state, pod logs and events.

It does not grant `secrets`, `configmaps`, `nodes/proxy`, `pods/exec`, `pods/attach`, `pods/portforward`, any proxy subresource, token creation, impersonation or any write. ConfigMaps are left out because they may carry environment values, and reading state does not need them.

## Scope

The directory holds the role only, without a binding or a service account. Pod logs and pod specs (environment variables set as plain values) may contain sensitive data.

## Verification

`make test-agent-access` checks the manifest against an allowlist.
