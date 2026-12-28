#!/usr/bin/env bash
# Removes the cluster containers, network and volumes; image caches stay until purge.sh
set -euo pipefail

repo=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
profile=${PROFILE:-local}
case $profile in
  local | local-lite) default_cluster=ai-platform-local ;;
  ci) default_cluster=ai-platform-ci ;;
  *) echo "unknown PROFILE: $profile (local, local-lite, ci)" >&2; exit 1 ;;
esac
cluster=${AIP_CLUSTER:-$default_cluster}
dir=${AIP_DIR:-$repo/.local/$cluster}

die() { echo "down.sh: $*" >&2; exit 1; }

[[ $cluster == ai-platform* ]] || die "cluster name must start with ai-platform"
[[ $dir == */.local/* ]] || die "state directory must be inside a .local directory: $dir"
docker info >/dev/null 2>&1 || die "Docker is not running"

for label in "talos.cluster.name=$cluster" "ai-platform.cluster=$cluster"; do
  ids=$(docker ps -aq --filter "label=$label")
  # -v removes anonymous volumes only, the named cache volumes stay
  # shellcheck disable=SC2086
  [[ -z $ids ]] || docker rm -f -v $ids >/dev/null
done
if docker network inspect "$cluster" >/dev/null 2>&1; then
  docker network rm "$cluster" >/dev/null || die "cannot remove network $cluster"
fi
rm -rf "${dir:?}"
echo "cluster $cluster removed"
