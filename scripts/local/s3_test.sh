#!/usr/bin/env bash
# Run: make test-local-s3 (needs Docker; starts only the S3 container, on its own network)
set -euo pipefail

repo=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
export PROFILE=local
export AIP_CLUSTER=ai-platform-s3-test-$$
export AIP_CACHE=$AIP_CLUSTER
subnet=${AIP_TEST_SUBNET:-10.231.58.0/24}
name=$AIP_CLUSTER-s3
volume=$AIP_CACHE-s3

fail() { echo "FAIL: $*" >&2; exit 1; }
ok() { echo "ok: $*"; }

work=$(mktemp -d)
network=
cleanup() {
  docker rm -f "$name" >/dev/null 2>&1 || true
  docker volume rm "$volume" >/dev/null 2>&1 || true
  [[ -z $network ]] || docker network rm "$AIP_CLUSTER" >/dev/null 2>&1 || true
  rm -rf "${work:?}" "$repo/.local/cache/${AIP_CACHE:?}"
}
trap cleanup EXIT

docker network create --subnet "$subnet" "$AIP_CLUSTER" >/dev/null
network=1

# the image owns /data as uid 1000, so s3.sh is given another uid, as on a CI runner
uid=$(($(id -u) + 1))
[[ $uid != 1000 ]] || uid=1001
mkdir "$work/bin"
# shellcheck disable=SC2016
printf '#!/bin/sh\ncase $1 in -u) echo %s ;; *) exec %s "$@" ;; esac\n' "$uid" "$(command -v id)" >"$work/bin/id"
chmod +x "$work/bin/id"

# the keys on disk belong to the real user, so the server cannot read them and the start has to fail
! PATH="$work/bin:$PATH" bash "$repo/scripts/local/s3.sh" start 2>"$work/err" || fail "the start did not fail"

image=$(sed -n 's/^image=//p' "$repo/scripts/local/s3.sh")
foreign=$(docker run --rm --network none --user 0 -v "$volume:/data:ro" --entrypoint find "$image" /data ! -user "$uid")
[[ -z $foreign ]] || fail "not owned by uid $uid in the volume: $(echo "$foreign" | xargs)"
ok "the server user owns the whole volume"

grep -qE '^[IWEF][0-9]{4} ' "$work/err" || fail "the container log is not in the error output: $(cat "$work/err")"
ok "a failed start shows the container log"
