# Argo Workflows

Runs the [night shift](../night-shift/README.md) form, with login through Keycloak (006 US4, T021). Namespace: `night-shift`.

**Not installed: T021 is open.** Besides this file, the directory holds only values and network policies. The values name the `argo-workflows` chart 2.0.23 (app v4.1.8); this has not been checked against the upstream chart, and the values have never been rendered with it.

## Values

`values.yaml`:

- CRDs are installed with the chart. The controller watches only `night-shift` and accepts only workflows that reference a `WorkflowTemplate` (`templateReferencing: Strict`).
- The chart creates no workflow service account; the accounts and roles are in [rbac.yaml](../night-shift/rbac.yaml).
- The server allows only SSO login, with RBAC by the `groups` claim. The client ID and secret come from the keys `client-id` and `client-secret` of the Secret `argo-sso`.
- `issuer` is a placeholder. `redirectUrl` is the localhost address that the local profile registers for the Keycloak client `night-shift` (`infra/envs/local/services`).

## Network

`network-policy.yaml`:

| Pod | Ingress | Egress |
| --- | --- | --- |
| Server | TCP 2746 from the `ingress` namespace | DNS, TCP 6443, TCP 8080 in the `keycloak` namespace |
| Controller | none | DNS, TCP 6443 |

Port 6443 is not restricted by address. An issuer at an address outside the `keycloak` namespace is not allowed by these rules.

## Missing for T021

- `Chart.yaml` and `Chart.lock` of a wrapper chart.
- Values nested under the dependency name once the wrapper exists; now they are at the top level.
- An Argo CD application in `clusters/<profile>/apps/`.
- The Secret `argo-sso`: nothing in the repository creates it. The Keycloak client ID is `night-shift`.
- The Keycloak issuer and redirect URL of each profile.
- Images pinned by digest: `values.yaml` sets none, and the [image policy](../../../policies/images/public-images.yaml) refuses a pod without one.
- Access to Keycloak: its [network policy](../../security/keycloak/network-policy.yaml) does not admit the `night-shift` namespace.
- Access from the gateway: its traffic has the Cilium identity `ingress`, which the `ingress` namespace rule above does not match; see [ingress](../../network/ingress/README.md).
- PKCE: the client requires `S256` (`infra/modules/keycloak`), but the [SSO code of Argo v4.1.8](https://github.com/argoproj/argo-workflows/blob/v4.1.8/server/auth/sso/sso.go) sends no code challenge, so login is expected to fail. This needs a decision before T021 can be finished.
- A live login check.

[admission.yaml](../night-shift/admission.yaml) must be applied before anyone gets access to the server.

## Verification

`make test-night-shift` checks the login and restriction values and the links of this file. It does not render the chart or check these network policies.
