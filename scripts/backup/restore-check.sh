#!/usr/bin/env bash
# Restore check (004 T023): the last line is "success" or "failure", and anything missing is a failure.
# prod needs RESTORE_KUBECONFIG of a temporary cluster and RESTORE_S3_FQDN; RESTORE_TIMEOUT and RESTORE_POLL are seconds.
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"

fail() {
  echo "failure${1:+: $1}"
  exit "${2:-1}"
}

(($# <= 1)) || fail "usage: restore-check.sh [local|prod]" 2

namespace=restore-check
secret=backup-s3-read

# the log of the weekly run is public, so tools are silent and only the verdict is printed
remote() { kubectl -n "$namespace" "$@" 2>/dev/null; }

restore_prod() {
  local fqdn=${RESTORE_S3_FQDN:-} found state deadline
  [[ -n ${RESTORE_KUBECONFIG:-} ]] || fail "RESTORE_KUBECONFIG is not set, there is no temporary cluster to restore into"
  [[ -f $RESTORE_KUBECONFIG ]] || fail "RESTORE_KUBECONFIG names no file"
  [[ $fqdn =~ ^[A-Za-z0-9.-]+$ ]] || fail "RESTORE_S3_FQDN is not set or is not a host name"
  [[ -f $root/platform/data/backup/templates/restore.yaml ]] || fail "the restore job is missing in platform/data/backup"
  { command -v helm && command -v kubectl; } >/dev/null || fail "helm and kubectl are required"
  export KUBECONFIG=$RESTORE_KUBECONFIG

  # the job belongs in a throwaway cluster, never next to the services
  found=$(remote get namespace argocd --ignore-not-found -o name) || fail "the temporary cluster does not answer"
  [[ -z $found ]] || fail "the cluster runs Argo CD, it is not a temporary one"
  remote get secret "$secret" -o name >/dev/null || fail "Secret $secret is missing in namespace $namespace"

  work=$(mktemp -d)
  helm template restore-check "$root/platform/data/backup" --namespace "$namespace" --set restore.enabled=true \
    --set-string "s3.fqdn=$fqdn" --show-only templates/restore.yaml >"$work/job.yaml" 2>/dev/null ||
    fail "the restore job does not render"
  # a job of an earlier run cannot be changed and would report an old result
  remote delete -f "$work/job.yaml" --ignore-not-found --wait >/dev/null || fail "cannot remove an earlier restore job"
  trap 'remote delete -f "$work/job.yaml" --ignore-not-found >/dev/null || true; rm -rf "${work:?}"' EXIT
  remote apply -f "$work/job.yaml" >/dev/null || fail "cannot create the restore job"

  deadline=$((SECONDS + ${RESTORE_TIMEOUT:-3700}))
  while true; do
    state=$(remote get job restore-check -o 'jsonpath={.status.conditions[?(@.status=="True")].type}') || state=''
    [[ $state != *Failed* ]] || fail "the restore job failed"
    [[ $state != *Complete* ]] || break
    ((SECONDS < deadline)) || fail "the restore job did not finish in time"
    sleep "${RESTORE_POLL:-15}"
  done
  echo success
}

case "${1:-local}" in
  local)
    grep -q '^test-restore:' "$root/Makefile" || fail "make test-restore does not exist yet (004 T018)"
    # inherited flags such as -n or -i would report success without a restore
    env -u MAKEFLAGS -u MFLAGS -u GNUMAKEFLAGS make -C "$root" test-restore || fail
    echo success
    ;;
  prod) restore_prod ;;
  *) fail "usage: restore-check.sh [local|prod]" 2 ;;
esac
