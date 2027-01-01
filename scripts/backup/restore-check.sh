#!/usr/bin/env bash
# Restore check (004 T023): the last line is "success" or "failure", and anything missing is a failure.
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"

fail() {
  echo "failure${1:+: $1}"
  exit "${2:-1}"
}

(($# <= 1)) || fail "usage: restore-check.sh [local|prod]" 2

case "${1:-local}" in
  local)
    grep -q '^test-restore:' "$root/Makefile" || fail "make test-restore does not exist yet (004 T018)"
    # inherited flags such as -n or -i would report success without a restore
    env -u MAKEFLAGS -u MFLAGS -u GNUMAKEFLAGS make -C "$root" test-restore || fail
    echo success
    ;;
  # no temporary cluster root and no in-cluster restore job exist, so no cloud command is run
  prod) fail "the restore in a temporary Nebius cluster is not implemented" ;;
  *) fail "usage: restore-check.sh [local|prod]" 2 ;;
esac
