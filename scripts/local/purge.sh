#!/usr/bin/env bash
# Removes the cluster and everything kept between runs: cache volumes and downloaded charts
set -euo pipefail

repo=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
cache=${AIP_CACHE:-ai-platform}
[[ $cache == ai-platform* && $cache != */* ]] || { echo "purge.sh: cache name must start with ai-platform" >&2; exit 1; }

"$repo/scripts/local/down.sh"

# later stages label the Git, registry and S3 volumes the same way
volumes=$(docker volume ls -q --filter "label=ai-platform.cache=$cache")
# shellcheck disable=SC2086
[[ -z $volumes ]] || docker volume rm $volumes >/dev/null || { echo "purge.sh: a cache volume is still in use" >&2; exit 1; }
rm -rf "${repo:?}/.local/cache/${cache:?}"
echo "caches of $cache removed"
