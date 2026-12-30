#!/usr/bin/env bash
# Checks the agent image: smoke_test.sh <image>; requires docker.
set -euo pipefail

image=${1:?specify the image}
docker image inspect "$image" >/dev/null || { echo "no such image $image" >&2; exit 1; }

die() {
  echo "Error: $*" >&2
  exit 1
}

user=$(docker image inspect --format '{{.Config.User}}' "$image")
[ "$user" = 1000:1000 ] || die "image user is '$user', not 1000:1000"

# The image runs as it does under compose: read-only, without capabilities and without a network.
timeout 180 docker run --rm --network none --read-only --cap-drop ALL --security-opt no-new-privileges \
  --tmpfs /tmp:exec --tmpfs /home/node:uid=1000,gid=1000,exec --tmpfs /run/agent:mode=1777 "$image" \
  bash -c 'set -e; echo smoke >/run/agent/token; opencode --version; git --version; opencode debug config >/dev/null; if command -v kubectl || test -w /opt/agent/plugins || test -e /usr/include/linux/version.h; then exit 1; fi' ||
  die "the image does not run confined"

echo "agent image: OK"
