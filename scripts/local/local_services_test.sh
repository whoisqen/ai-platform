#!/usr/bin/env bash
# Run: make test-local-services (needs Docker and talosctl; no cluster, uses its own Docker network)
set -euo pipefail

repo=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
export PROFILE=local
export AIP_CLUSTER=${AIP_CLUSTER:-ai-platform-svc-test}
export AIP_CACHE=${AIP_CACHE:-ai-platform-svc-test}
export AIP_DIR=$repo/.local/$AIP_CLUSTER
subnet=${AIP_TEST_SUBNET:-10.231.57.0/24}
prefix=${subnet%.*}
git_sh=$repo/scripts/local/git.sh
registry_sh=$repo/scripts/local/registry.sh
# the node side of the network is played by containers with git and wget
client_git=quay.io/argoproj/argocd:v3.6.7@sha256:a7a33ec4006a976e962585ba7333777e5c065ba92e7860b4d5f8a91f6e826910
busybox=docker.io/library/busybox:1.37@sha256:5b0da975d434fb4475a57a353c505122dffbe8b066b7414a3a4391e20bc41028

fail() { echo "FAIL: $*" >&2; exit 1; }
ok() { echo "ok: $*"; }
containers() { docker ps -aq --filter "label=ai-platform.cluster=$AIP_CLUSTER" | sort; }
volumes() { docker volume ls -q --filter "label=ai-platform.cache=$AIP_CACHE" | sort; }
on_network() { docker run --rm --network "$AIP_CLUSTER" "$@"; }
network() {
  docker network create --subnet "$subnet" --label talos.owned=true --label "talos.cluster.name=$AIP_CLUSTER" "$AIP_CLUSTER" >/dev/null
}

[[ -x $git_sh ]] || fail "scripts/local/git.sh is missing"
[[ -x $registry_sh ]] || fail "scripts/local/registry.sh is missing"
[[ -z $(containers)$(volumes) ]] || fail "leftovers of $AIP_CLUSTER exist"
! docker network inspect "$AIP_CLUSTER" >/dev/null 2>&1 || fail "network $AIP_CLUSTER already exists"

work=$(mktemp -d)
pushed_tag=
cleanup() {
  status=$?
  [[ -z $pushed_tag ]] || docker rmi "$pushed_tag" >/dev/null 2>&1 || true
  "$repo/scripts/local/purge.sh" >"$work/cleanup.log" 2>&1 || cat "$work/cleanup.log" >&2
  rm -rf "${work:?}"
  exit "$status"
}
trap cleanup EXIT

! "$git_sh" start >/dev/null 2>&1 || fail "git.sh starts without the cluster network"
! "$registry_sh" start >/dev/null 2>&1 || fail "registry.sh starts without the cluster network"
ok "both need the cluster network"
network

"$git_sh" start
"$registry_sh" start
ids=$(containers)
[[ $(wc -l <<<"$ids") -eq 3 ]] || fail "expected 3 containers, got: $ids"
"$git_sh" start
"$registry_sh" start
[[ $(containers) == "$ids" ]] || fail "a repeated start recreated containers"
ok "start is idempotent"

for id in $ids; do
  [[ -z $(docker inspect "$id" --format '{{index .Config.Labels "talos.cluster.name"}}') ]] || fail "a service is labeled as a Talos node"
  [[ $(docker inspect "$id" --format '{{.Config.Image}}') == *@sha256:* ]] || fail "an image is not pinned by digest"
  while read -r address; do
    [[ -z $address || $address == 127.0.0.1 ]] || fail "a port is published on $address"
  done < <(docker inspect "$id" --format '{{range .NetworkSettings.Ports}}{{range .}}{{println .HostIp}}{{end}}{{end}}')
done
[[ $(volumes | tr '\n' ' ') == "$AIP_CACHE-git $AIP_CACHE-registry " ]] || fail "unexpected volumes: $(volumes)"
ok "pinned images, no public ports, own names and labels"

# git: push from the host, read from the network
src=$work/src
git init -q -b main "$src"
commit() { git -C "$src" -c user.name=test -c user.email=test@example.invalid commit -q --allow-empty -m "$1"; }
commit first
export AIP_GIT_SOURCE=$src
"$git_sh" push
url=$("$git_sh" url)
[[ $url == "git://$prefix."*/ai-platform.git ]] || fail "unexpected url: $url"
remote_sha() { on_network --entrypoint git "$client_git" ls-remote "$url" "refs/heads/$1" | cut -f1; }
[[ $(remote_sha main) == $(git -C "$src" rev-parse HEAD) ]] || fail "the pushed commit is not readable from the network"
commit second
"$git_sh" push HEAD feature/x
[[ $(remote_sha feature/x) == $(git -C "$src" rev-parse HEAD) ]] || fail "push of a named branch failed"
subject=$(on_network --entrypoint sh "$client_git" -c "git clone -q -b feature/x $url /tmp/c && git -C /tmp/c log -1 --format=%s")
[[ $subject == second ]] || fail "clone from the network failed"
! on_network --entrypoint sh "$client_git" -c \
  "git clone -q $url /tmp/c && git -C /tmp/c push -q origin HEAD:refs/heads/intruder" >/dev/null 2>&1 || fail "push over the network succeeded"
[[ -z $(remote_sha intruder) ]] || fail "the network client created a branch"
ok "git: host pushes, the network only reads"

# registry: push from the host, read from the network
address=$("$registry_sh" address)
push_address=$("$registry_sh" push-address)
[[ $address == "$prefix."*:5000 ]] || fail "unexpected address: $address"
[[ $push_address == 127.0.0.1:* ]] || fail "unexpected push address: $push_address"
docker image inspect "$busybox" >/dev/null 2>&1 || docker pull -q "$busybox" >/dev/null
pushed_tag=$push_address/aip-test/busybox:t1
docker tag "$busybox" "$pushed_tag"
digest=$(docker push "$pushed_tag" | sed -n 's/.*digest: \(sha256:[0-9a-f]*\).*/\1/p')
[[ -n $digest ]] || fail "push did not report a digest"
accept='Accept: application/vnd.oci.image.index.v1+json,application/vnd.oci.image.manifest.v1+json,application/vnd.docker.distribution.manifest.list.v2+json,application/vnd.docker.distribution.manifest.v2+json'
manifest_digest() {
  on_network "$busybox" sh -c "wget -qO- --header '$accept' http://$address/v2/aip-test/busybox/manifests/$digest | sha256sum" | cut -d' ' -f1
}
[[ sha256:$(manifest_digest) == "$digest" ]] || fail "the pushed image is not readable from the network"
upload=$(on_network "$busybox" wget -S -O /dev/null --post-data= "http://$address/v2/aip-test/busybox/blobs/uploads/" 2>&1 || true)
grep -q ' 405 ' <<<"$upload" || fail "upload over the network is not rejected: $upload"
ok "registry: host pushes by 127.0.0.1, the network only reads by digest"

# the patch must be accepted by Talos
"$registry_sh" mirror-patch >"$work/mirror.yaml"
grep -qx "name: $address" "$work/mirror.yaml" || fail "mirror patch does not name $address"
talosctl gen config test "https://$prefix.2:6443" --config-patch "@$work/mirror.yaml" --output "$work/talos" >"$work/gen.log" 2>&1 ||
  { cat "$work/gen.log" >&2; fail "Talos rejects the mirror patch"; }
talosctl validate --config "$work/talos/worker.yaml" --mode container >/dev/null || fail "Talos config with the mirror is invalid"
grep -q "http://$address" "$work/talos/worker.yaml" || fail "mirror is missing in the node config"
# shellcheck disable=SC2016
for call in '"$repo/scripts/local/git.sh" start' '"$repo/scripts/local/registry.sh" start' '--config-patch "@$dir/local-registry.yaml"'; do
  grep -qF -- "$call" "$repo/scripts/local/up.sh" || fail "up.sh does not contain $call"
done
ok "Talos accepts the mirror patch and up.sh uses it"

# down keeps the data, purge removes it
"$repo/scripts/local/down.sh"
[[ -z $(containers) ]] || fail "containers remain after down"
! docker network inspect "$AIP_CLUSTER" >/dev/null 2>&1 || fail "network remains after down"
[[ $(volumes | wc -l) -eq 2 ]] || fail "down changed the volumes"
network
"$git_sh" start
"$registry_sh" start
[[ $(remote_sha feature/x) == $(git -C "$src" rev-parse HEAD) ]] || fail "git data is lost after down"
[[ sha256:$(manifest_digest) == "$digest" ]] || fail "registry data is lost after down"
ok "down removes containers and keeps data"
"$repo/scripts/local/purge.sh"
[[ -z $(containers)$(volumes) ]] || fail "containers or volumes remain after purge"
ok "purge removes the data"
echo "PASS"
