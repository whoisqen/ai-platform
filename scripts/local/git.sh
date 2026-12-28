#!/usr/bin/env bash
# Git storage outside the cluster for Argo CD: start | push [ref [branch]] | url; PROFILE is local, local-lite or ci
set -euo pipefail

repo=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
profile=${PROFILE:-local}
case $profile in
  local | local-lite) default_cluster=ai-platform-local ;;
  ci) default_cluster=ai-platform-ci ;;
  *) echo "unknown PROFILE: $profile (local, local-lite, ci)" >&2; exit 1 ;;
esac
cluster=${AIP_CLUSTER:-$default_cluster}
cache=${AIP_CACHE:-ai-platform}
name=$cluster-git
volume=$cache-git
# the Argo CD image of the platform already has git with git-daemon; keep the tag in step with its chart
image=quay.io/argoproj/argocd:v3.6.7@sha256:a7a33ec4006a976e962585ba7333777e5c065ba92e7860b4d5f8a91f6e826910
root=/home/argocd
bare=$root/ai-platform.git

die() { echo "git.sh: $*" >&2; exit 1; }

# the address is fixed inside the cluster network, so Argo CD keeps it between runs
address() {
  local subnet
  subnet=$(docker network inspect "$cluster" --format '{{range .IPAM.Config}}{{.Subnet}}{{end}}' 2>/dev/null) ||
    die "network $cluster does not exist, run make local first"
  [[ $subnet == *.0/24 ]] || die "network $cluster must be a /24, got $subnet"
  echo "${subnet%.0/24}.231"
}

start() {
  local ip
  ip=$(address)
  if docker container inspect "$name" >/dev/null 2>&1; then
    docker start "$name" >/dev/null
  else
    docker volume create --label "ai-platform.cache=$cache" "$volume" >/dev/null
    # receive-pack stays off: the network only reads, so a pod cannot change what Argo CD deploys
    docker run -d --name "$name" --network "$cluster" --ip "$ip" --memory 128m --init \
      --read-only --cap-drop ALL --security-opt no-new-privileges \
      --label "ai-platform.cache=$cache" --label "ai-platform.cluster=$cluster" \
      -v "$volume:$root" --entrypoint git "$image" \
      daemon --reuseaddr --export-all --base-path="$root" --forbid-override=receive-pack "$root" >/dev/null
  fi
  docker exec "$name" sh -c "[ -e $bare/HEAD ] || git init -q --bare -b main $bare"
  for _ in $(seq 30); do
    ! docker exec "$name" git ls-remote "git://127.0.0.1/ai-platform.git" >/dev/null 2>&1 || return 0
    sleep 1
  done
  die "$name does not answer, see docker logs $name"
}

# writes go through docker exec, so no port is published and no credentials are needed
push() {
  local source=${AIP_GIT_SOURCE:-$repo} ref=${1:-HEAD} branch=${2:-}
  [[ -n $branch ]] || branch=$(git -C "$source" rev-parse --abbrev-ref "$ref")
  [[ -n $branch && $branch != HEAD ]] || die "name the branch: git.sh push <ref> <branch>"
  [[ $(docker container inspect "$name" --format '{{.State.Running}}' 2>/dev/null) == true ]] ||
    die "$name is not running, run git.sh start"
  git -C "$source" -c protocol.ext.allow=always push --quiet --force \
    "ext::docker exec -i $name %S $bare" "$ref:refs/heads/$branch"
}

case ${1:-} in
  start) start ;;
  push) push "${@:2}" ;;
  url) ip=$(address); echo "git://$ip/ai-platform.git" ;;
  *) die "usage: git.sh start | push [ref [branch]] | url" ;;
esac
