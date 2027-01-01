# Destroy-and-restore test

`full_test.sh` (009 T007) writes control records into OpenBao, takes a snapshot with the backup job, checks it in S3, deletes the local cluster with its volumes, rebuilds it from the last commit, restores the snapshot as in the [runbook](../../docs/runbooks/disaster-recovery.md) and compares the records. S3, the image caches and the unseal key are kept.

**It cannot pass today.** `clusters/local` has no backup application, so preflight stops and nothing is deleted.

```bash
AIP_DISASTER_CONFIRM=ai-platform-local mise exec -- tests/disaster/full_test.sh
python3 -B tests/disaster/full_script_test.py  # offline, fake tools
```

The confirmation must equal the cluster name (`AIP_CLUSTER`, default `ai-platform-local`). Only `PROFILE=local` is accepted. Before deleting, preflight checks that the unseal key file matches Secret `openbao/openbao-unseal` and lies in a `.local` directory outside the cluster state. The duration of every step and the total are printed and saved to `.local/disaster/report-<run>.txt`, also when the run fails. `AIP_DR_TIMEOUT` (default 900) limits each wait, in seconds.

## Missing before it can run

- `clusters/local/apps/backup.yaml`, an Argo CD application for `platform/data/backup` with `values-local.yaml`.
- `s3.cidrs` and `s3.port` for local storage in `platform/data/backup/values-local.yaml` (`scripts/local/s3.sh address`), otherwise the upload is blocked.
- `Secret` `backup/backup-s3` with the writer key of `scripts/local/s3.sh`; nothing creates it.

## What it does not cover

- US2.3: Keycloak and the chat are not installed in local, so sign-in, chat history and rights are not checked.
- PostgreSQL and MongoDB are not restored. The script refuses to run when such a database or application is present.
- Model requests and new copies after the restore (runbook Verify 5 and 6).
- The backup jobs start with the new cluster, before the restore, although the runbook turns them on last. A scheduled run in that window stores a copy of the empty OpenBao. Older copies stay.
- Kubernetes Secrets made from the passwords of the new cluster are not rewritten with the restored values. Nothing in local uses them today.

## Unverified

The script has only run against fake tools. Not verified: a live cluster, the backup job and its network access, the signed S3 requests against SeaweedFS, the S3 data surviving `down.sh` and `up.sh`, the OpenBao restore and Kubernetes login after it, the timeouts, and `shellcheck`. No duration was measured, so SC-002 is not met.
