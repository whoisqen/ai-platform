# Keycloak realm

Realm, groups, clients, sessions and second factor of `specs/003-identity-security/contracts/groups.md` (003, T014). Keycloak itself is installed by `platform/security/keycloak/`.

`access.json` is the single list of which group may use which service. The module builds groups and clients from it; services enforce it from the `groups` claim of a verified token. `tests/access/groups_test.py` compares it with the contract.

## Choices

The contract names no clients, redirect URIs or session lengths, so these are assumptions:

- Clients: `chat`, `agent-api` (public, for the coding agent), `argocd`, `grafana`, `night-shift`, `kubectl` (public, for the cluster login with `kubelogin`), `netbird` (the identity provider of the VPN; redirect `https://<vpn domain>/oauth2/callback`). Each token carries only its own audience.
- Login session: 1 hour idle, 10 hours at most. Access tokens live 15 minutes, as the contract requires.
- `platform-admins` gets no Keycloak administration role: time-limited rights are task T024.

The second factor is a one-time code (TOTP), required by default; a user without a generator sets one up at the first login. The platform realm refuses password grants for every client.

## Prod: two accounts

This module manages one realm and nothing in `master`. Prod applies it with a narrow account; what needs rights in `master` is applied once by a person.

| Step | Root | Account |
| --- | --- | --- |
| 1. Once | `infra/envs/prod/keycloak-bootstrap` (module `keycloak-bootstrap`): creates the empty `platform` realm, requires the second factor in `master`, refuses password grants there, creates the CI account | `bootstrap`, the temporary service account of the first start |
| 2. Once | Delete the client `bootstrap` in the `master` realm in the admin console; then set `adminClient.id: ""` in the private prod values and roll that out; only then delete the Secret `keycloak-admin-client` | the human administrator |
| 3. Every change | `infra/envs/prod/services` (this module) | `opentofu` |

The account `opentofu` holds only `manage-realm`, `manage-clients` and `manage-users` of the client `platform-realm`. It cannot read `master` users, change `master` flows, grant itself roles or create realms. It can still change everything inside the `platform` realm, including its second factor and its users' passwords. **The CI account can delete the realm**, and with it every user, group, client and second factor: `manage-realm` allows it. `scripts/ci/infra.sh plan` runs `scripts/checks/infra_policy.py --plan` on every plan and stops before the upload if the plan deletes or replaces a `keycloak_realm`. The check does not limit the account itself: whoever holds its secret can delete the realm through the admin API.

Its default scopes include `kc-admin-api`: Keycloak 26.8 answers 401 on the admin API without it.

The order in step 2 matters: while `adminClient.id` is set, the pod requires the Secret and does not start without it.

Step 1:

```bash
export TF_ENCRYPTION=... KEYCLOAK_CLIENT_SECRET=...   # secret keycloak-admin-client
tofu -chdir=infra/envs/prod/keycloak-bootstrap init -backend-config="path=$PWD/.local/keycloak-bootstrap.tfstate"
tofu -chdir=infra/envs/prod/keycloak-bootstrap apply -var-file=<private>/keycloak-bootstrap.tfvars
tofu -chdir=infra/envs/prod/keycloak-bootstrap output -raw ci_client_secret   # store in OpenBao and the CI environment
```

The first apply of step 3 imports the realm. Never destroy the bootstrap root: that deletes the realm.

What stays manual:

- Between the first start and step 1 the bootstrap administrator has a password only, and the realm `platform` between steps 1 and 3 has no users. Do not publish the server before step 3.
- The human administrator enrols a code generator at the first console login. Keycloak marks the bootstrap user as temporary: replace it with a permanent one.
- Changes in `master` are not checked for drift by CI.
- On a server whose `master` realm already exists no `bootstrap` client is created; add it by hand before step 1.
- A flow chosen for a single client overrides the realm; none is set here, and none may be added without the second factor.

## Apply locally

`make local` runs `scripts/local/realm.sh`. It skips while the profile has no `keycloak` application (003/T013); with one it waits for the deployment (`AIP_KEYCLOAK_TIMEOUT`, seconds). Otherwise it port-forwards `svc/keycloak` to `http://localhost:8080` (`AIP_KEYCLOAK_PORT`), applies `infra/envs/local/services` as the administrator of Secret `keycloak/keycloak-admin` and sets the passwords of the test users from OpenBao (`scripts/local/bootstrap-secrets.sh`).

The state holds client secrets and stays in `.local/<cluster>/keycloak.tfstate`. Test users come from `clusters/local/users.yaml` without passwords.

## Checks

`make test-infra` for the modules, `make test-infra-keycloak` for the local root, `make test-infra-envs` for the prod roots, all with a mocked provider.
