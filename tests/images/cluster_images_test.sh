#!/usr/bin/env bash
# Run: make test-local-pins (needs talosctl on PATH; no Docker or network)
set -euo pipefail

repo=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
up=$repo/scripts/local/up.sh
work=$(mktemp -d)
trap 'rm -rf "${work:?}"' EXIT

problems=0
problem() { echo "FAIL: $*" >&2; problems=$((problems + 1)); }
ok() { echo "ok: $*"; }
value() { sed -n "s/^$1=//p" "$2"; }

kubernetes_version=$(value kubernetes_version "$up")
talos_image=$(value talos_image "$up")
talosctl_version=$(sed -n 's/^talosctl *= *"\(.*\)"/\1/p' "$repo/mise.toml")

if [[ $talos_image == "ghcr.io/siderolabs/talos:v$talosctl_version@sha256:"* ]]; then
  ok "Talos node image matches talosctl $talosctl_version"
else
  problem "Talos node image $talos_image does not match talosctl $talosctl_version from mise.toml"
fi

# up.sh without image-patch support would create a cluster, so it is only called when it has it
for scope in all controlplane; do
  : >"$work/$scope.yaml"
  if grep -q 'image-patch' "$up"; then bash "$up" image-patch "$scope" >"$work/$scope.yaml"; fi
done
patches=()
[[ ! -s $work/all.yaml ]] || patches+=(--config-patch "@$work/all.yaml")
[[ ! -s $work/controlplane.yaml ]] || patches+=(--config-patch-control-plane "@$work/controlplane.yaml")
talosctl gen config test https://10.5.0.2:6443 --kubernetes-version "$kubernetes_version" \
  "${patches[@]}" --output "$work/out" >"$work/gen.log" 2>&1 || { cat "$work/gen.log" >&2; exit 1; }

image_of() { # kind file
  awk -v kind="$1" '/^---/ {found = 0} $0 == "kind: " kind {found = 1} found && $1 == "image:" {print $2; exit}' "$2"
}
check() { # kind file
  local image
  image=$(image_of "$1" "$2")
  if [[ $image =~ :v${kubernetes_version//./\\.}@sha256:[0-9a-f]{64}$ ]]; then
    ok "$1 in ${2##*/}: $image"
  else
    problem "$1 in ${2##*/} is not pinned by digest: ${image:-no image}"
  fi
}
check KubeletConfig "$work/out/controlplane.yaml"
check KubeletConfig "$work/out/worker.yaml"
for kind in KubeAPIServerConfig KubeControllerManagerConfig KubeSchedulerConfig; do
  check "$kind" "$work/out/controlplane.yaml"
done

# the patches must reach the cluster that up.sh creates
# shellcheck disable=SC2016
for flag in '--config-patch "@$dir/images.yaml"' '--config-patch-controlplanes "@$dir/images-controlplane.yaml"'; do
  grep -qF -- "$flag" "$up" || problem "up.sh does not pass $flag to talosctl cluster create"
done

((problems == 0)) || exit 1
echo "PASS"
