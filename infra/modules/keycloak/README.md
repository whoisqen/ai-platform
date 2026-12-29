# Keycloak realm

Realm, groups, clients, sessions and second factor of `specs/003-identity-security/contracts/groups.md` (003, T014). Keycloak itself is installed by `platform/security/keycloak/`.

`access.json` is the single list of which group may use which service. The module builds groups and clients from it; services enforce it from the `groups` claim of a verified token. `tests/access/groups_test.py` compares it with the contract.

## Choices

The contract names no clients, redirect URIs or session lengths, so these are assumptions:

- Clients: `chat`, `agent-api` (public, for the coding agent), `argocd`, `grafana`, `night-shift`. Each token carries only its own audience.
- Login session: 1 hour idle, 10 hours at most. Access tokens live 15 minutes, as the contract requires.
- `platform-admins` gets no Keycloak administration role: time-limited rights are task T024.

The second factor is a one-time code (TOTP), required by default; a user without a generator sets one up at the first login. The platform realm refuses password grants for every client.

## Master realm

With `require_second_factor` (the default, used by `infra/envs/prod/services`) the module also binds the login flows of the `master` realm: administrators need a one-time code and password grants are refused. Local turns it off and keeps the built-in `master` flows.

After that binding OpenTofu cannot log in with a user name and password, so prod uses the service account `opentofu`, which `platform/security/keycloak/` creates at the first start from the Secret `keycloak-admin-client`. The secret is read from `KEYCLOAK_CLIENT_SECRET`.

What stays manual:

- Between the first start and the first `tofu apply` the bootstrap administrator has a password only. Do not publish the server in that window.
- The bootstrap administrator has to enrol a code generator at its first console login. Keycloak marks the bootstrap accounts as temporary: replace them with permanent ones.
- On a server whose `master` realm already exists the service account is not created; add it by hand before the first apply.
- A flow chosen for a single client overrides the realm; none is set here, and none may be added without the second factor.

## Apply locally

Not yet part of `make local` (`scripts/local/up.sh`). With Keycloak on `http://localhost:8080`:

```bash
export KEYCLOAK_USER=... KEYCLOAK_PASSWORD=...
tofu -chdir=infra/envs/local/services init -backend-config="path=$PWD/.local/keycloak.tfstate"
tofu -chdir=infra/envs/local/services apply
```

The state holds client secrets and must stay under `.local/`. Test users come from `clusters/local/users.yaml` without passwords; `scripts/local/bootstrap-secrets.sh` is to set them (003/T009).

## Checks

`make test-infra` for the module, `make test-infra-keycloak` for the local root, both with a mocked provider.
