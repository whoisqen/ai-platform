# Argo Workflows

Runs the [night shift](../night-shift/README.md) form, with login through Keycloak (006 US4, T021). Namespace: `night-shift`.

**No profile installs it: T021 is open.** The chart wraps `argo-workflows` 2.0.23 (app v4.1.8) with images pinned by digest; it renders and passes the image and pod policies, and has never run in a cluster.

## Values

`values.yaml`:

- Minimal CRDs from the chart (`crds.full: false`): the installer image of the full ones is not published for this tag.
- The controller watches **every** namespace (a ClusterRole), so it also runs the `model-tests` and `model-release` workflows. `workflowNamespaces` only places the chart's workflow RBAC, which is off; accounts and roles of workflow pods are in [rbac.yaml](../night-shift/rbac.yaml).
- `templateReferencing: Strict` holds for the whole controller: a workflow without `workflowTemplateRef` is refused.
- The server runs with `--namespaced`, allows only SSO login, and holds the Role of `templates/server-rbac.yaml` in `night-shift` instead of the chart's ClusterRole.
- `redirectUrl` and `issuer` are the local and placeholder ones; `values-prod.yaml` replaces them.

`values-prod.yaml` adds the `ExternalSecret` `argo-sso`, the HTTPRoute on the `platform` gateway and the Cilium policies for the gateway and the issuer. The client ID `night-shift` is a value, the client secret comes from OpenBao `night-shift/argo-sso` (property `client-secret`).

## Network

| Pod | Ingress | Egress |
| --- | --- | --- |
| Server | TCP 2746 from the `ingress` namespace; in prod from the Cilium gateway | DNS, TCP 6443, TCP 8080 in the `keycloak` namespace; in prod TCP 443 on cluster nodes (public issuer) |
| Controller | none | DNS, TCP 6443 |

Port 6443 is not restricted by address.

## Open before T021 is done

- An Argo CD application in `clusters/<profile>/apps/`, and one for [night-shift](../night-shift/README.md).
- Keycloak: PKCE off for the `night-shift` client (`infra/modules/keycloak`) and its network policy admitting this server.
- `workflows.example.test` on the gateway certificate.
- `model-premerge` of [model-tests](../model-tests/premerge.yaml) embeds its spec, which `Strict` refuses; it has to reference a `WorkflowTemplate`.
- A live check: login, the server's narrowed rights, issuer access and one workflow run.

[admission.yaml](../night-shift/admission.yaml) must be applied before anyone gets access to the server.

## Verification

- `make test-data-automation`: renders the chart (downloads the pinned archive) and checks images, rights, login values, directions and policies.
- `make test-night-shift`: login and restriction values and the links of this file.
