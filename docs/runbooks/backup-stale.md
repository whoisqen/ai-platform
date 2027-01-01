# Stale backup

The `backup.job_last_success` alert: no successful run of a backup CronJob for more than 12 hours. Backups must be created every 6 hours. Rule: [backup.yaml](../../observability/alerts/backup.yaml).

## Limits

The CronJobs exist in Git: `<database>-backup` (six-hourly), `-backup-daily` and `-backup-weekly` from [platform/data/postgres](../../platform/data/postgres/README.md) once a database is listed, and `openbao-backup` from [platform/data/backup](../../platform/data/backup/README.md). No backup CronJob is deployed in `local` yet: there is no application for `platform/data/backup` and no database is listed, so the alert is expected there without a `cronjob` label. The rule watches job success only, not the object in storage, and excludes the daily and weekly tiers. The commands below have not been run against a cluster with backups; restore verification (004 T023) does not exist yet.

## Two cases

- **The `cronjob` label is present**: the CronJob exists (or existed just now), but there has been no success for more than 12 hours.
- **There is no `cronjob` label**: Prometheus sees no backup CronJob at all. It was not created, was deleted or renamed (the name does not contain `backup`), or kube-state-metrics is not working. If `get cronjobs -A` shows a backup CronJob, look for the cause in the name or in kube-state-metrics, not in the backup itself.

## Diagnosis

From the repository root. In `local`:

```bash
export KUBECONFIG="$PWD/.local/ai-platform-local/kubeconfig"
mise exec -- kubectl get cronjobs -A
```

Then for the CronJob from the `namespace` and `cronjob` labels:

```bash
NS=<namespace>
CRONJOB=<cronjob>
mise exec -- kubectl -n "$NS" describe cronjob/"$CRONJOB"
mise exec -- kubectl -n "$NS" get jobs --sort-by=.metadata.creationTimestamp
mise exec -- kubectl -n "$NS" get events --sort-by=.lastTimestamp
mise exec -- kubectl -n "$NS" logs job/<job> --all-containers --tail=100
```

Check: that `suspend: true` is not set, that the database and the storage are reachable, that the disk is not full, and that a network policy has not rejected the connection.

## Action

After removing the cause, run the backup without waiting for the schedule:

```bash
JOB="$CRONJOB-manual-$(date +%s)"
mise exec -- kubectl -n "$NS" create job "$JOB" --from=cronjob/"$CRONJOB"
mise exec -- kubectl -n "$NS" wait --for=condition=complete job/"$JOB" --timeout=30m
```

For a failed Job, `wait` will wait the full 30 minutes, so in another terminal (with the same `KUBECONFIG`, `NS`, `JOB`) watch:

```bash
mise exec -- kubectl -n "$NS" get job/"$JOB"
mise exec -- kubectl -n "$NS" logs job/"$JOB" --all-containers --tail=100
```

If the CronJob has disappeared, restore it from Git rather than creating it by hand. Do not delete existing backups: the storage retention rule removes old ones.

## OpenBao backup and key

An OpenBao backup without the unseal key is useless. Where the prod key is kept is described in row R6 of [secrets.md](../secrets.md); the backup and the key are held by two different people. Do not copy the key into tickets, logs or the verification cluster.

## Closing

Make sure the Job completed successfully and the alert is gone: a successful manual run may not update the CronJob's last success time (not verified), in which case the next scheduled run closes the alert. A successful Job does not prove that the backup can be restored: it counts as valid only after a restore verification.
