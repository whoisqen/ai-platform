# Platform backups

Backups of data that belongs to no database chart. Now: a raft snapshot of OpenBao (004, T021). PostgreSQL copies are in [postgres](../postgres/README.md); MongoDB copies are added by stage 007. Release and namespace: `backup`.

**Not functional yet:** OpenBao does not allow the job to log in or connect until the three changes below are made.

## What runs

CronJob `openbao-backup`, every 6 hours: log in with a 10-minute ServiceAccount token (audience `openbao`), `bao operator raft snapshot save`, upload to `openbao/<time>-<pod>.snap` with a `.sha256` file next to it. The retention of the prefix `openbao/` (14 days, FR-006) is 004/T022.

The namespace is not `openbao` on purpose: the job never has the unseal key, and a snapshot is useless without it (R6 in [secrets.md](../../../docs/secrets.md)).

## Depends on

- `Secret` `backup-s3` in namespace `backup` with `endpoint`, `bucket`, `access-key-id`, `secret-access-key` (S11). The key must be able to write and not delete.
- With TLS (all profiles except local): `Secret` `openbao-ca` with `ca.crt` in namespace `backup`. `local`, `local-lite` and `ci` install with `values-local.yaml`.
- `s3.cidrs` and `s3.port`: the address of the storage; empty means no traffic to it.
- In `platform/security/openbao`: a policy, an auth role and an ingress rule.

```hcl
path "sys/storage/raft/snapshot" {
  capabilities = ["read"]
}
```

Role `auth/kubernetes/role/openbao-backup`: `bound_service_account_names = ["openbao-backup"]`, `bound_service_account_namespaces = ["backup"]`, `audience = "openbao"`, that policy, `token_ttl` and `token_max_ttl` of 10 minutes.

```yaml
- from:
    - namespaceSelector: {matchLabels: {kubernetes.io/metadata.name: backup}}
      podSelector: {matchLabels: {app.kubernetes.io/name: openbao-backup}}
  ports:
    - {protocol: TCP, port: 8200}
```

Self-init runs only on empty storage, so an existing OpenBao needs the policy and role added by its administrator.

No Argo CD Application is added yet.

## Check

`mise exec -- python3 -B tests/gitops/openbao_backup_test.py` (needs PyYAML from `scripts/ci/requirements.txt`, helm and kyverno).

In throwaway containers with the pod's user, a read-only root and no capabilities, the rendered snapshot script (its login line replaced by a token with only the policy above) saved a snapshot, and the upload script sent it to `rclone serve s3` with matching checksum. A token with only that policy could not list mounts. Not verified: the Kubernetes login, a cluster, the upload to real storage, network policies, the S3 region (none is set), restore, resource limits and `scratchSize`.
