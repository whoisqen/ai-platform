#!/usr/bin/env bash
# Image registry outside the cluster: start | address | push-address | mirror-patch; PROFILE is local, local-lite or ci
set -euo pipefail

profile=${PROFILE:-local}
case $profile in
  local | local-lite) default_cluster=ai-platform-local ;;
  ci) default_cluster=ai-platform-ci ;;
  *) echo "unknown PROFILE: $profile (local, local-lite, ci)" >&2; exit 1 ;;
esac
cluster=${AIP_CLUSTER:-$default_cluster}
cache=${AIP_CACHE:-ai-platform}
# nodes read from one container, the host writes through another that the cluster network cannot reach
name=$cluster-registry
push_name=$cluster-registry-push
volume=$cache-registry
image=docker.io/library/registry:3@sha256:b16f50434f3fc0f545c4b340b166b0d80f229c027859729bff1407396d006586

die() { echo "registry.sh: $*" >&2; exit 1; }

# image references use this address, so it stays the same between runs
address() {
  local subnet
  subnet=$(docker network inspect "$cluster" --format '{{range .IPAM.Config}}{{.Subnet}}{{end}}' 2>/dev/null) ||
    die "network $cluster does not exist, run make local first"
  [[ $subnet == *.0/24 ]] || die "network $cluster must be a /24, got $subnet"
  echo "${subnet%.0/24}.230:5000"
}

run() { # container docker-run-arguments...
  local container=$1
  shift
  if docker container inspect "$container" >/dev/null 2>&1; then
    docker start "$container" >/dev/null
    return
  fi
  docker run -d --name "$container" --memory 256m --user 1000:1000 \
    --read-only --cap-drop ALL --security-opt no-new-privileges \
    --label "ai-platform.cache=$cache" --label "ai-platform.cluster=$cluster" \
    -e OTEL_TRACES_EXPORTER=none -v "$volume:/var/lib/registry" "$@" "$image" >/dev/null
}

ready() { # container
  for _ in $(seq 30); do
    ! docker exec "$1" wget -q -O /dev/null http://127.0.0.1:5000/v2/ 2>/dev/null || return 0
    sleep 1
  done
  die "$1 does not answer, see docker logs $1"
}

start() {
  local ip
  ip=$(address)
  ip=${ip%:*}
  docker volume create --label "ai-platform.cache=$cache" "$volume" >/dev/null
  # a new volume belongs to root, the registry does not run as root
  docker run --rm --network none --user 0 -v "$volume:/var/lib/registry" --entrypoint chown "$image" 1000:1000 /var/lib/registry
  run "$name" --network "$cluster" --ip "$ip" -e 'REGISTRY_STORAGE_MAINTENANCE_READONLY={"enabled":true}'
  run "$push_name" -p 127.0.0.1::5000
  ready "$name"
  ready "$push_name"
}

case ${1:-} in
  start) start ;;
  address) address ;;
  push-address)
    docker port "$push_name" 5000/tcp 2>/dev/null || die "$push_name is not running, run registry.sh start"
    ;;
  mirror-patch)
    endpoint=$(address)
    printf -- '---\napiVersion: v1alpha1\nkind: RegistryMirrorConfig\nname: %s\nendpoints:\n  - url: http://%s\n' "$endpoint" "$endpoint"
    ;;
  *) die "usage: registry.sh start | address | push-address | mirror-patch" ;;
esac
