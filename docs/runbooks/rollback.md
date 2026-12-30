# Rollback and emergency manual changes

Git defines the state of the platform, so a rollback is a revert commit. Neither procedure below has been run on a cluster as written. Rollback time is measured by `AIP_LIVE=1 KUBECONFIG=<local> tests/gitops/rollback_test.sh`, which has not been run on a cluster yet (002 T024). The delivery and kubeconfig commands are for `local`; no `prod` cluster exists.

## Roll back a release

1. Find the merge to undo: `git log --first-parent --oneline origin/main`.
2. Revert it in a branch and open a pull request. The required checks run as for any change.

   ```bash
   git fetch origin
   git switch -c revert-<topic> origin/main
   git revert <sha>        # a merge commit needs -m 1
   git push -u origin revert-<topic>
   ```

3. After the merge, deliver the commit. In `local` Argo CD reads the Git storage next to the cluster, not GitHub:

   ```bash
   git switch main && git pull --ff-only
   mise exec -- scripts/local/git.sh push HEAD main
   export KUBECONFIG="$PWD/.local/ai-platform-local/kubeconfig"
   mise exec -- kubectl -n argocd annotate applications --all argocd.argoproj.io/refresh=normal --overwrite
   ```

4. Check that every application is `Synced` and `Healthy`, then check the affected service itself:

   ```bash
   mise exec -- kubectl -n argocd get applications
   ```

## What a revert does not undo

- Data and database migrations. Restore data from a backup; see [backup-stale.md](backup-stale.md) for the current state of backups.
- Secrets and accounts created by hand, listed in [secrets.md](../secrets.md).
- Cloud resources. Revert the code and apply it as described in [infra-apply.md](infra-apply.md).
- Deletions. `prune` removes resources that the revert removes from Git, including volume claims and CRDs that do not carry a keep annotation. Read the diff before merging.

## Emergency manual change

Use it only when waiting for a pull request would extend an outage. The `root` application restores the settings of the other applications, so pause `root` first. While it is paused, no change to any `Application` manifest is delivered.

```bash
export KUBECONFIG="$PWD/.local/ai-platform-local/kubeconfig"
APP=<application>
NOSYNC='{"spec":{"syncPolicy":{"automated":null}}}'
mise exec -- kubectl -n argocd patch application root --type merge -p "$NOSYNC"
mise exec -- kubectl -n argocd patch application "$APP" --type merge -p "$NOSYNC"
```

Make the change with `kubectl` and record what was changed, when and why. Do not put secrets or production addresses into the record.

## Return to Git

Within 24 hours:

1. Put the change into a pull request, or drop it if it is no longer needed.
2. After the merge and delivery, re-enable `root`. It restores automatic sync of the application from Git, and the application then reverts anything that is not in Git.

   ```bash
   mise exec -- kubectl apply -f clusters/local/root.yaml
   ```

3. Check that every application is `Synced` and `Healthy`.
