# Keycloak

Single sign-on of the platform (003, T013) with its own PostgreSQL database. Realm, groups and clients are described by `infra/modules/keycloak/` (T014).

Keycloak 26.8.4 and PostgreSQL 18.7 by digest, one replica each. Upstream Keycloak 26.8.4 tests against PostgreSQL 18 and the operator default 19 is not verified, so the database sets its image.

## Own templates instead of a chart

Keycloak publishes no Helm chart. The official operator brings cluster-wide CRDs and more permissions than one instance needs, and third-party charts add their own images and defaults. The service is a Deployment, a Service and a CloudNativePG `Cluster`.

## Depends on

- `platform/data/postgres/`: the operator watches the `postgres` namespace only, so the `Cluster` and its password live there.
- Secrets, none of which this chart creates:

| Secret | Namespace | Keys |
| --- | --- | --- |
| `keycloak-db` (type `kubernetes.io/basic-auth`) | `postgres` and `keycloak` | `username` (must be `keycloak`), `password` |
| `keycloak-admin` | `keycloak` | `username`, `password` |
| `keycloak-db-backup` (type `kubernetes.io/basic-auth`, prod only) | `postgres` | `username` (must be `keycloak_backup`), `password` |
| `keycloak-admin-client` (prod only, for the one-time bootstrap) | `keycloak` | `client-secret` |

  In `prod` `templates/external-secrets.yaml` fills them from the `SecretStore` `openbao` of each namespace ([OpenBao](../openbao/README.md)); the paths are in [secrets.md](../../../docs/secrets.md). Elsewhere they are created outside the chart.
- Argo CD: only `local` installs it; release and namespace are `keycloak`.

## Profiles

A profile sets `hostname`. `local` is served by the platform gateway at `https://keycloak.localhost:8443` (`clusters/local/apps/keycloak.yaml`); the route publishes only `/realms/platform` and `/resources`. The admin API stays behind a port-forward, which `scripts/local/realm.sh` uses.

`local-lite` and `ci` have no application yet and serve `http://localhost:8080`:

```bash
kubectl -n keycloak port-forward svc/keycloak 8080:8080
```

`values-prod.yaml` holds invented addresses; the real ones come from the private configuration, TLS ends at the ingress, and `hostnameAdmin` keeps the admin console off the public address (SC-005). The ingress must also not publish `/admin` and `/realms/master`.

## Hardening

The root filesystem is read-only. `start` without a prebuilt image writes build output into `lib`, so an init container copies `lib` to a volume. Every start therefore takes longer than with an optimized own image.

The bootstrap administrator is temporary by design: after installation create a permanent one and delete it. In prod `infra/modules/keycloak/` then requires a second factor in the `master` realm, and the profile adds the temporary service account `bootstrap`. It applies `infra/envs/prod/keycloak-bootstrap` once and is then deleted; CI uses the narrow account `opentofu`, whose default scopes include `kc-admin-api` (without it Keycloak 26.8 answers 401). The steps are in the [module README](../../../infra/modules/keycloak/README.md).

## Network

Only the directions of `network-policy.yaml` are allowed.

## Vulnerabilities

Checked on 2026-12-29: the latest [advisories](https://github.com/keycloak/keycloak/security/advisories), including GHSA-6qm4-x97f-55fh (critical), GHSA-xpwp-2pcm-8xq3, GHSA-95cx-vmr5-3cmr and GHSA-j97h-3f8r-mrjr, list affected ranges below 26.8.4. Images were not scanned.

## Checks

Without a cluster: `make test-keycloak`. Login and access against a running Keycloak:

```bash
AIP_LIVE=1 AIP_KEYCLOAK_ADMIN_USER=... AIP_KEYCLOAK_ADMIN_PASSWORD=... python3 tests/access/groups_test.py
```

`AIP_KEYCLOAK_URL` defaults to `http://localhost:8080`, `AIP_SECOND_FACTOR=1` expects a one-time code at login, in the `master` realm too. There the test logs in to the admin API as the CI account with `AIP_KEYCLOAK_ADMIN_CLIENT_ID` and `AIP_KEYCLOAK_ADMIN_CLIENT_SECRET`; the user variables then only serve the checks of the administrator.

Installation in a cluster, the operator creating the database, network policies and resource limits are not verified on a live cluster.
