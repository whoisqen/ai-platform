#!/usr/bin/env bash
# Checks the indexer image: smoke_test.sh <image>; requires docker.
set -euo pipefail

image=${1:?specify the image}
docker image inspect "$image" >/dev/null || { echo "no such image $image" >&2; exit 1; }

die() {
  echo "Error: $*" >&2
  exit 1
}

user=$(docker image inspect --format '{{.Config.User}}' "$image")
[ "$user" = 65532:65532 ] || die "image user is '$user', not 65532:65532"

run=(timeout 60 docker run --rm --network none --read-only --tmpfs /tmp --cap-drop ALL
  --security-opt no-new-privileges --memory 128m)

# the indexer does not start without its settings
if out=$("${run[@]}" "$image" 2>&1); then
  die "indexer started without settings"
fi
[[ $out == *"INDEXER_CONFIG is required"* ]] || die "unexpected failure: $out"

# Git sources need git, its mirror clone in the writable directory and the HTTPS helper
"${run[@]}" --entrypoint /usr/bin/git "$image" init -q --bare /tmp/repo.git || die "git init failed"
out=$("${run[@]}" --entrypoint /usr/bin/git "$image" ls-remote https://git.invalid/r.git 2>&1) && die "resolved git.invalid"
[[ $out == *"Could not resolve host"* ]] || die "git cannot use HTTPS: $out"
echo "OK indexer"
