# Threat model and residual risks

Scope: [spec 003](../specs/003-identity-security/spec.md) (identity, secrets, network). Written for 003 T025 on 2026-12-31 by reading the code. Nothing here was checked on a live cluster or cloud. A control "in code" may not be applied by any profile; the tables say so where that was found.

## Assets

| Asset | Why it matters |
| --- | --- |
| Employee prompts, documents, code, department indexes | Must stay inside the platform; a leak between departments blocks a release |
| Identities, groups, Keycloak signing keys | A forged token carries the rights of any group |
| Secrets: OpenBao contents, unseal key, cluster keys, state password | Full access to services or the cluster ([secrets](secrets.md)) |
| Git repository, images, OpenTofu state | They define what runs; state also holds secrets |
| Audit records and backups | Investigation and recovery |

## Actors

| Actor | Starting access |
| --- | --- |
| Internet attacker | The public VPN server and the public repository |
| Employee | VPN, login, the services of their groups |
| Compromised pod, dependency or model | The network and permissions of that pod |
| Coding agent | A user token; a read-only cluster role that is not bound yet |
| Administrator, CI | Certificates, state, the CI account of Keycloak |

## Trust boundaries

1. Internet to VPN server: the only public address among the servers (allocated in `infra/modules/nodes`); its open ports are set in `infra/modules/network`.
2. VPN to cluster nodes: HTTPS for verified devices, the Kubernetes and Talos APIs for administrators.
3. Gateway and tool servers: a signed token decides what a request may do.
4. Pod to pod and pod to internet: network policies. Some egress to outside services is allowed on purpose, for example Datadog in the EU (`platform/monitoring/datadog`) and GitHub and PyPI for release jobs (`platform/automation/model-release`).
5. Cluster to secret store: OpenBao logins by ServiceAccount.
6. Git to cluster: Argo CD applies `main`; Kyverno checks pods.

## Threats and controls

| # | Threat | Control and where | Check |
| --- | --- | --- | --- |
| 1 | Secret committed to the public repository | gitleaks in `.pre-commit-config.yaml` and over history in `.github/workflows/checks.yml` | `make test-secret-scan` |
| 2 | Secret as a literal in a manifest | `policies/secrets` (not applied, R1) | `make test-policies` |
| 3 | Stored secrets read or lost | `platform/security/openbao` (static auto-unseal, per-role policies, no kept root token), delivery by `platform/security/external-secrets` (one namespace) | `make test-secrets`, `make test-external-secrets` |
| 4 | Login with a stolen password | TOTP flow, no password grant, lockout in `infra/modules/keycloak` | `make test-infra`, `make test-groups` |
| 5 | Forged token, or access to another group's service or model | Signature, issuer, audience and groups checked in `apps/gateway` and `apps/mcp-servers/internal/auth`; matrix in `infra/modules/keycloak/access.json` | `make test-gateway`, `make test-mcp-servers`, `make test-groups` |
| 6 | Disabled employee keeps access | 15 minute access tokens (`infra/modules/keycloak`) | `make test-groups` (live part is off by default) |
| 7 | Model or service sends data out | Model pods have no egress (`serving/chart`); per-service policies in `platform`; default deny in `policies/network` (not applied, R1) | `make test-serving-network`, `make test-network` |
| 8 | Root or privileged pod, unpinned or unsigned image | `policies/pods`, `policies/images` (not applied in `local` and `prod`, R1) | `make test-policies`, `make test-policy-exceptions`, `make test-policy-profiles` |
| 9 | Unverified device or stranger enters the network | NetBird login and posture check in `infra/modules/netbird`; ports fixed in `infra/modules/network` | `make test-infra` |
| 10 | Lockout when Keycloak or the VPN is down | Certificates and a time-limited rule for one address: [runbook](runbooks/admin-access.md) | `make test-admin-runbook`, `make test-infra` |
| 11 | Administrator misuses or keeps elevated rights | One-hour token, narrow role: `platform/security/admin-access` (not applied, R2) | `make test-admin-rights` |
| 12 | Agent changes the cluster or reads secrets | Read-only role `platform/security/agent-access` (bound to nobody yet) | `make test-agent-access` |
| 13 | Change to `main` reaches the cluster unreviewed | Branch ruleset in `infra/modules/github` (no environment calls the module) | `make test-infra` |
| 14 | Code from a model repository runs inside the model server and sends data out (005 T050) | `--trust-remote-code` only for `qwen-shared` and `qwen-closed` (`serving/chart`, catalog check); approved revision and `SHA256SUMS` sum pinned by test; each file checked by the weights Job (`serving/weights`, R10); weights mounted read-only; no egress in the model `NetworkPolicy` | `make test-models`, `make test-serving-network` |

## Requirements of spec 003

"Met in code" means written and covered by an offline check at most, not proven on a cluster.

| Requirement | Status | Gap |
| --- | --- | --- |
| FR-001 | Partly | Keycloak is enabled only in `prod` and 003 T013 is open. The `local` gateway has no token check and `local` has no second factor (the latter is assumed by the spec). The local NetBird administrator signs in with a password only, on a public port. OpenBao and the Kubernetes API do not use Keycloak |
| FR-002 | Partly | Groups come from signed tokens in the gateway, tool servers, Argo CD and Grafana settings. The API server does not accept Keycloak tokens |
| FR-003 | Met in code | Pattern scanning cannot prove that no secret exists |
| FR-004 | Met in code | Restart and the 2 minute target (SC-002) not measured in a cluster |
| FR-005 | Not met | No profile applies the default deny. A pod that no policy selects can talk to anything |
| FR-006 | Met in code | Egress of model pods is empty in the chart; `make test-network-policies` checks the forbidden directions on the manifests |
| FR-007 | Partly | Code and runbook exist, never run; 003 T020 is open |
| FR-008 | Not met | 003 T024 is open, see R2 |

## Residual risks

Ordered by impact. None is accepted by a person yet.

| # | Risk | What would reduce it |
| --- | --- | --- |
| R1 | Default deny, pod, secret and image policies are not applied in `local` or `prod`: only `policies/gateway` is (`ci` also gets the image policies). Spec scenarios 1.4, 3.2 and 3.3 do not hold on a cluster | Apply them after the system-pod exceptions are checked live; GPU Operator pods have no exception and are expected to be rejected (not verified). The Datadog cluster agent now passes the pod rules (offline check) |
| R10 | `qwen-shared` and `qwen-closed` run Python from the checkpoint (`--trust-remote-code`, the owner's decision in [005 research](../specs/005-model-serving/research.md)). The repository holds only the checksums of these files and records no security review of their content. The code is inside the server that receives the prompts, images and video of its model: `qwen-closed` serves `hr`, `accounting` and `management`; `qwen-shared` serves the other groups of `general`, the DeepSeek fallback and the `qwen-closed` requests while that pool has no healthy replica (`apps/gateway`). The network policy blocks connections the server opens, not its replies: the code can read and change answers and tool calls, carry data from other requests in them, and write to logs and metrics. The files are checked by the weights Job, which no Application in `clusters/prod` deploys. The `check-weights` init container only compares the `.verified` marker with a value that is public in this repository, so whoever can write the weights volume afterwards can change the code: a weights Job of any record, any other pod in `models` that mounts the claim (the `night-shift-run` account may create Jobs there), and whoever controls the storage behind it. Neither the flag nor these limits were observed on a live cluster | Review the checkpoint code at the approved revision; hash the files again before the server starts; allow only the weights Job to write the volume |
| R2 | Administrator actions are not reliably recorded (FR-008). `admin-access` is applied by nothing and its group cannot log in, so administrators use permanent certificates. The repository configures no audit collection for the API server or Talos, OpenBao audit stays in pod output, Keycloak admin events and NetBird traffic logs are off, and cloud console actions are outside the platform | OIDC on the API server, applied admin role, audit policy and collection to storage the administrator cannot edit |
| R3 | The unseal key is a cluster `Secret`, not held in a KMS. Cluster administrators can decrypt the whole store; OpenBao administrators can grant themselves reading through a new policy and role. The second holder of the key and the root key store are not named | A KMS seal when one exists; two named holders; alerts on policy changes |
| R4 | The state password and certificates are single points: state holds cluster and VPN secrets, certificates bypass Keycloak and are long-lived, rotation of cluster keys is not described | Restricted root key store, written and rehearsed rotation |
| R5 | The CI account can delete the Keycloak realm. The plan check blocks such plans, not the use of its secret directly. Changes in the `master` realm are not checked for drift | Protect the CI secret, export and back up the realm |
| R6 | Every VPN peer counts as staff: the posture check is versions and an optional process, which a user can imitate. Publication of the Keycloak login page, which NetBird login and SC-005 depend on, is not configured in `infra` | Managed device certificates or attestation; decide how the login page is exposed |
| R7 | Traffic inside the cluster is not encrypted, including token signing keys fetched over HTTP; OpenBao uses TLS only in `prod`. Some policies allow the API server port to any address | Cilium transparent encryption; Cilium entity rules instead of port-only rules |
| R8 | Much is not wired or deployed: `infra/modules/netbird`, `infra/modules/kms` and `infra/modules/github` are called by no environment; most service secrets are still created by hand; `admin-access` and `agent-access` have no application | Finish the open tasks, then review this document again |
| R9 | Kyverno does not check `kube-system` and its own namespace, and whoever can write there can exempt or run pods; when it is down, new pods are refused | Limit rights to those namespaces |

## Not verified

- Every control on a live cluster: enforcement of network policies and admission, login and second factor, token expiry, secret delivery within 5 minutes, unseal after restart, audit output.
- Every cloud part: security rules, VPN installation and restore, emergency login (SC-004 plans run only against a mocked provider; SC-006 and SC-007 wait for 003 T026 and T027).
- Images and dependencies were not scanned for vulnerabilities as part of this review.
- Data handling inside applications (prompts in logs, leaks between departments) belongs to specs 004 and 007 and is not assessed here.
- Review this document after 003 T013, T020 and T024.
