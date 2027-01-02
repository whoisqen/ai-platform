# OpenBao

The secret store of the platform with automatic unseal (003, T006). Chart `openbao` 0.30.9, OpenBao 2.7.4, image pinned by digest, one server with raft storage. Release and namespace: `openbao`.

## Depends on

- Secret `openbao-unseal` with the unseal key: created by `scripts/local/keys.sh apply`, the chart does not contain it.
- A StorageClass for the volume, the Kubernetes API server and cluster DNS.
- In `prod`: the CRDs and controllers of cert-manager and External Secrets, and the consumer namespaces ([external-secrets](../external-secrets/README.md)).
- For the example: the External Secrets CRDs and namespace `postgres` ([external-secrets](../external-secrets/README.md)).

`make local` does not install OpenBao, and `clusters/<profile>/apps/openbao.yaml` is not added yet.

## Install in local

```bash
mise exec -- scripts/local/keys.sh apply
export KUBECONFIG=.local/ai-platform-local/kubeconfig
mise exec -- helm repo add openbao https://openbao.github.io/openbao-helm
mise exec -- helm dependency build platform/security/openbao
mise exec -- helm upgrade --install openbao platform/security/openbao \
  --namespace openbao -f platform/security/openbao/values-local.yaml
```

The example `SecretStore` and `ExternalSecret` for `secret/postgres/example` is enabled with `--set example.enabled=true` after External Secrets is installed.

## TLS

Every profile must choose: `tls.enabled` and the opposite value in `openbao.global.tlsDisable`. Without both the chart does not render.

- `local`, `local-lite`, `ci` (`values-local.yaml`): TLS off, tokens and values travel in plain HTTP inside the cluster.
- `prod` (`values-prod.yaml`): TLS on, certificates from cert-manager ([ingress](../../network/ingress/README.md), which must be installed first).

`templates/certificates.yaml` creates the internal CA: ClusterIssuer `openbao-selfsigned` signs Certificate `openbao-internal-ca` in `ingress` (the cluster resource namespace of cert-manager), and ClusterIssuer `openbao-ca` issues from it:

- `openbao/openbao-tls` with the names `openbao.openbao.svc`, `openbao-0.openbao-internal` and the address `127.0.0.1`;
- `Secret` `openbao-ca` in every namespace with a `SecretStore` and in `backup`; readers use its `ca.crt`, and its own certificate allows client authentication only.

A `ValidatingAdmissionPolicy` lets only namespace `openbao` request anything but a client certificate from `openbao-ca`. Whoever can read Secrets in `ingress`, or create issuers or certificates in `openbao`, can still pose as the server.

OpenBao does not notice a renewed certificate by itself. The server certificate is renewed 90 days before it ends: restart the pod in that window (`kubectl -n openbao delete pod openbao-0`).

The `manifests` check (`scripts/ci/manifests.py`) renders `local-lite` and `ci` with `values-local.yaml`.

OpenBao does not notice a renewed certificate by itself: restart the pod. Nothing was applied to prod.

## Unseal

Every profile uses `seal "static"` with a key file from Secret `openbao-unseal`, so no person is needed after a pod restart.

`prod` should unseal through Nebius KMS, but OpenBao has no seal for it and the platform has no KMS plugin (003/T007). The fallback from the research is used: the key is a file on an encrypted disk (system boot disks use Nebius managed encryption, `infra/modules/nodes`). The key in `infra/modules/kms` is not used. Unlike KMS, whoever can read the Secret can copy the key. The administrator creates it once, before the first install, and keeps a copy outside the cloud, apart from the OpenBao backups ([secrets.md](../../../docs/secrets.md), R6):

```bash
(umask 077 && head -c 32 /dev/urandom >unseal.key)
kubectl -n openbao create secret generic openbao-unseal --from-file=unseal.key
# Move unseal.key to the root key store, then delete the file.
```

`local`, `local-lite` and `ci`: the key is in `.local/openbao/unseal.key` (outside Git) and in Secret `openbao-unseal`. Without `seal.config` the chart does not render.

### Rotating the static key (prod)

Once a year or after an incident. Rotation does not undo a leak: whoever has the old key and an older snapshot can still decrypt it, so after a leak the stored secrets must be reissued too. The seal takes the new key and keeps the old one as `previous_key`; on start OpenBao encrypts its root key again with the new one.

1. Make `unseal-2.key` as above and take the current `unseal.key` from the root key store. Put both into the Secret:

   ```bash
   kubectl -n openbao create secret generic openbao-unseal \
     --from-file=unseal.key --from-file=unseal-2.key --dry-run=client -o yaml |
     kubectl -n openbao replace -f -
   ```

2. In Git set in `values-prod.yaml` (and the expected values in `tests/secrets/unseal_test.sh`):

   ```hcl
   seal "static" {
     current_key_id  = "prod-2"
     current_key     = "file:///openbao/unseal/unseal-2.key"
     previous_key_id = "prod-1"
     previous_key    = "file:///openbao/unseal/unseal.key"
   }
   ```

3. After the change is applied, restart the server (`kubectl -n openbao delete pod openbao-0`) and check `bao status`: `Sealed false`.
4. Keep `previous_key` and the old key for as long as snapshots made with it are kept (14 days, 004/T021): restoring one needs it. Then remove `previous_key_id`, `previous_key` and `unseal.key` from the Secret, restart and check again.

The next rotation uses `prod-3` and `unseal-3.key`. The key replacement and restart were tried once in a throwaway container with `bao operator init`; not tried: the cluster, and restoring an old snapshot with `previous_key`.

Losing the key makes the data unreadable. `keys.sh` never replaces an existing key, neither in the file nor in the cluster, and does not create a new one while the Secret exists.

## Initial configuration

Self-init (`initialize` in `values.yaml`) runs once, on empty storage: KV v2 at `secret/`, audit, policies and roles. OpenBao revokes the root token itself, there are no recovery keys.

- Changes of roles or policies in Git are **not applied** to existing storage. Apply them with the admin login below, or recreate the storage in local.
- If self-init fails, OpenBao refuses to unseal. Delete the StatefulSet and the PVC `data-openbao-0` (all data) and install again.

## Who reads, writes and administers

| Role | Who logs in | Policy | Permissions | Token lifetime |
| --- | --- | --- | --- | --- |
| `external-secrets-postgres` | ServiceAccount `external-secrets-openbao` in `postgres` (External Secrets issues the token) | `external-secrets-postgres` | `read` on `secret/data/postgres/*` | 10 min, at most 1 h |
| `secrets-writer` | ServiceAccount `openbao-writer` in `openbao` | `secrets-writer` | `create`, `update` on `secret/data/postgres/*`; `read`, `list` on `secret/metadata/postgres/*`; reads no values | 10 min |
| `openbao-admin` | ServiceAccount `openbao-admin` in `openbao` | `openbao-admin` | manages ACL policies and Kubernetes auth roles; no direct access to secrets, mounts, auth methods, audit or token creation | 10 min |
| `openbao-backup` | ServiceAccount `openbao-backup` in `backup` ([backup](../../data/backup/README.md)) | `openbao-backup` | `read` on `sys/storage/raft/snapshot`; the snapshot holds every secret, encrypted with the unseal key | 10 min |

Local profiles add one role, `local-accounts` (ServiceAccount `openbao-local` in `openbao`): `create`, `update` and `read` on `secret/data/local/*`. `scripts/local/bootstrap-secrets.sh` uses it for the initial passwords of the test accounts and of Keycloak (003/T009); `prod` does not have it. Self-init applies it only to empty storage, so a local store created earlier has to be recreated.

All roles accept only tokens with `aud: openbao`. The `default` policy lets a token act on itself only.

**The admin restriction is not a barrier against a malicious administrator.** Whoever writes policies and roles can write a policy that reads secrets and a role that uses it. The admin cannot change its own policy and role or `default`, and cannot read secrets directly, so such an escalation takes visible steps in the audit log. It can also remove or widen the reader and writer roles. Root tokens cannot be issued by an auth method.

Outside OpenBao the access is defined by Kubernetes permissions, and the OpenBao audit does not see it:

- whoever reads a `Secret` in `postgres` sees the delivered values;
- whoever can issue a token of `openbao-admin`, `openbao-writer` or `external-secrets-openbao` (`serviceaccounts/token`) gets the permissions of that role;
- whoever reads Secret `openbao-unseal` and the disk can decrypt the whole store. These are cluster administrators.

Log in as administrator (in prod the CLI in the pod trusts `ca.crt` through `BAO_CACERT`):

```bash
token=$(kubectl -n openbao create token openbao-admin --audience openbao --duration 10m |
  kubectl -n openbao exec -i openbao-0 -- bao write -field=token auth/kubernetes/login role=openbao-admin jwt=-)
printf '%s\n' "$token" | kubectl -n openbao exec -i openbao-0 -- \
  sh -c 'read -r BAO_TOKEN; export BAO_TOKEN; bao policy list'
unset token
```

Write a value (it does not appear in command arguments):

```bash
token=$(kubectl -n openbao create token openbao-writer --audience openbao --duration 10m |
  kubectl -n openbao exec -i openbao-0 -- bao write -field=token auth/kubernetes/login role=secrets-writer jwt=-)
read -rs value
printf '%s\n%s' "$token" "$value" | kubectl -n openbao exec -i openbao-0 -- \
  sh -c 'read -r BAO_TOKEN; export BAO_TOKEN; bao kv put -mount=secret postgres/example password=-'
unset token value
```

## Consumers in prod

`consumers` in `values-prod.yaml` gives every namespace a policy and a role `external-secrets-<namespace>` bound to ServiceAccount `external-secrets-openbao` of that namespace (token 10 min, at most 1 h): `read` on `secret/data/<namespace>/*`, plus the exact paths listed in `reads`. The same list widens `secrets-writer` (`create`, `update`, no reading of values) and creates one `SecretStore` `openbao` per namespace, `postgres` included. The paths and property names are in [secrets.md](../../../docs/secrets.md#openbao-paths).

A new consumer is an entry in `consumers`, a controller in [external-secrets](../external-secrets/README.md) and a row in `secrets.md`; on existing storage the administrator adds the policy and role too. The admin login cannot enable a new auth method or mount (for example for Keycloak) directly: it takes an additional policy and role that grant `sys/auth/*` or `sys/mounts/*`, visible in the audit log, or new storage.

## Audit

The device `audit "file" "stdout"` writes to the pod's stdout: every request and response, values and tokens as HMAC. Read it with `kubectl -n openbao logs openbao-0`. These logs disappear with the pod and with rotation; whether Loki collects them is not verified. If the audit cannot be written, OpenBao rejects requests.

## Network and security

- Ingress on 8200 only from External Secrets pods and the backup CronJob pods; egress only to DNS and the API server. Writing and administration go through `kubectl exec`.
- The `ClusterRoleBinding` to `system:auth-delegator` is needed to check tokens with TokenReview.
- The injector, the UI and other chart components are disabled.

## Check

```bash
mise exec -- make test-secrets                  # no cluster: chart from github.com and Kubernetes schemas
AIP_CONTAINER=1 mise exec -- make test-secrets  # also throwaway Docker containers, as CI does
AIP_LIVE=1 mise exec -- make test-secrets       # also a live cluster with OpenBao, External Secrets and the example
```

The container check logs in with test `userpass` users that have the same policies, so it does not check the Kubernetes login, delivery into a `Secret`, the 5 minute target, network rules or resource limits. None of this was run on a live cluster.
