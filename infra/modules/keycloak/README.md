# Keycloak realm

Realm, groups, clients, sessions and second factor of `specs/003-identity-security/contracts/groups.md` (003, T014). Keycloak itself is installed by `platform/security/keycloak/`.

`access.json` is the single list of which group may use which service. The module builds groups and clients from it; services enforce it from the `groups` claim of a verified token. `tests/access/groups_test.py` compares it with the contract.

## Choices

The contract names no clients, redirect URIs or session lengths, so these are assumptions:

- Clients: `chat`, `agent-api` (public, for the coding agent), `argocd`, `grafana`, `night-shift`. Each token carries only its own audience.
- Login session: 1 hour idle, 10 hours at most. Access tokens live 15 minutes, as the contract requires.
- `platform-admins` gets no Keycloak administration role: time-limited rights are task T024.

The second factor is a one-time code (TOTP), required by default; a user without a generator sets one up at the first login. Password grants are refused for every client. The `master` realm is not managed here.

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
