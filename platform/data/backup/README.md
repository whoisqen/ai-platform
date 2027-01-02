# Platform backups

Backups of data that belongs to no database chart. Now: a raft snapshot of OpenBao (004, T021). PostgreSQL copies are in [postgres](../postgres/README.md). Release and namespace: `backup`.

## What runs

CronJob `openbao-backup`, every 6 hours: log in with a 10-minute ServiceAccount token (audience `openbao`), `bao operator raft snapshot save`, upload to `openbao/<time>-<pod>.snap` with a `.sha256` file next to it. The retention of the prefix `openbao/` (14 days, FR-006) is 004/T022.

The namespace is not `openbao` on purpose: the job never has the unseal key, and a snapshot is useless without it (R6 in [secrets.md](../../../docs/secrets.md)).

CronJobs `mongodb-backup`, `-daily` and `-weekly` (007, T006), rendered with `mongodb.enabled` (on in `values-prod.yaml`): `mongodump` of the chat database to `6h/mongodb`, `daily/mongodb` and `weekly/mongodb`, so the retention rules of 004/T022 apply. They need `Secret` `mongodb-backup` with the key `uri` in namespace `backup`. `make test-restore-mongo` (needs Docker) dumps with the rendered script and restores into an empty server.

## Restore check job

`templates/restore.yaml` (004, T023) is a Job for a temporary cluster: it takes the newest `6h/postgres/keycloak-db` dump younger than 12 hours, checks its SHA-256, restores it into a PostgreSQL server inside the pod and runs `restore.query`. It prints `success` and exits 0, or exits non-zero; tool output is discarded because it may quote data. The pod reads with its own read-only key in `Secret` `backup-s3-read` and reaches only DNS and the storage.

```bash
helm template restore-check platform/data/backup --namespace restore-check \
  --values platform/data/backup/values.yaml --values platform/data/backup/values-restore.yaml \
  --show-only templates/restore.yaml
```

## Depends on

- `Secret` `backup-s3` in namespace `backup` with `endpoint`, `bucket`, `access-key-id`, `secret-access-key` (S11). The key must be able to write and not delete.
- With TLS (all profiles except local): `Secret` `openbao-ca` with `ca.crt` in namespace `backup`. `local`, `local-lite` and `ci` install with `values-local.yaml`.
- `s3.cidrs` or `s3.fqdn` and `s3.port`: the address of the storage; both empty means no traffic to it. `values-prod.yaml` holds the placeholder name `storage.example.invalid`.
- In prod `ExternalSecret`s fill the Secrets from OpenBao through the `SecretStore` `openbao`: `backup-s3` and `mongodb-backup` in `backup`, and `backup-s3` and `keycloak-db-backup` in `postgres` for the [database dumps](../postgres/README.md). They live in this chart because the `postgres` Application syncs before External Secrets exists.
- From [openbao](../../security/openbao/README.md): the policy and auth role `openbao-backup` and the ingress rule for these pods.

Self-init runs only on empty storage. On an existing OpenBao its administrator (`openbao-admin`) writes the policy and role:

```bash
printf 'path "sys/storage/raft/snapshot" { capabilities = ["read"] }\n' | bao policy write openbao-backup -
bao write auth/kubernetes/role/openbao-backup bound_service_account_names=openbao-backup \
  bound_service_account_namespaces=backup audience=openbao token_policies=openbao-backup token_ttl=10m token_max_ttl=10m
```

No Argo CD Application is added yet.

## Check

`mise exec -- python3 -B tests/gitops/openbao_backup_test.py` (needs PyYAML from `scripts/ci/requirements.txt`, helm and kyverno).

In throwaway containers with the pod's user, a read-only root and no capabilities, the rendered snapshot script (its login line replaced by a token with only the policy above) saved a snapshot, and the upload script sent it to `rclone serve s3` with matching checksum. A token with only that policy could not list mounts. Not verified: the Kubernetes login, a cluster, the upload to real storage, network policies, the S3 region (none is set), restore, resource limits and `scratchSize`.
