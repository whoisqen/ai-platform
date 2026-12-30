#!/usr/bin/env bash
# Measures a rollback by revert (SC-001); without AIP_LIVE=1 only the broken and the revert commit are checked.
set -euo pipefail

repo=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
chart=platform/delivery/example
limit=${AIP_LIMIT_SECONDS:-600}

fail() {
  echo "FAIL: $*" >&2
  exit 1
}

mkdir -p "$repo/.local"
work=$(mktemp -d "$repo/.local/rollback-test.XXXXXX")
pushed=
cleanup() {
  # the Git storage gets the original commit back, also after a failure
  [[ -z $pushed ]] || AIP_GIT_SOURCE=$repo "$repo/scripts/local/git.sh" push HEAD main ||
    echo "WARNING: push HEAD back with scripts/local/git.sh push HEAD main" >&2
  rm -rf "${work:?}"
}
trap cleanup EXIT

# the commits are made in a copy, the repository of the user is not touched
git clone -q "$repo" "$work/clone"
commit() {
  git -C "$work/clone" -c user.name=rollback-test -c user.email=rollback-test@example.invalid -c commit.gpgsign=false "$@"
}
start=$(git -C "$work/clone" rev-parse HEAD)
broken_image="docker.io/library/busybox:broken@sha256:$(printf '0%.0s' {1..64})"
sed -i "s#^image: .*#image: $broken_image#" "$work/clone/$chart/values.yaml"
commit commit -qam "rollback test: broken release"
broken=$(git -C "$work/clone" rev-parse HEAD)
commit revert --no-edit HEAD >/dev/null
reverted=$(git -C "$work/clone" rev-parse HEAD)

render() { # commit
  git -C "$work/clone" checkout -q "$1"
  helm template example "$work/clone/$chart" --namespace example
}
grep -qF "image: $broken_image" <<<"$(render "$broken")" || fail "the broken release does not reach the Deployment"
[[ $(render "$reverted") == "$(render "$start")" ]] || fail "the revert does not restore the previous manifests"
echo "PASS: the broken release and its revert"

if [[ ${AIP_LIVE:-} != 1 ]]; then
  echo "NOT CHECKED: rollback time needs AIP_LIVE=1 and a cluster"
  exit 0
fi

[[ -n ${KUBECONFIG:-} ]] || fail "set KUBECONFIG of the local cluster"
[[ $(kubectl config current-context) == *@ai-platform-* ]] || fail "KUBECONFIG does not point to an ai-platform cluster"

state() {
  kubectl -n argocd get application example -o jsonpath='{.status.sync.status}/{.status.health.status}/{.status.sync.revision}'
}
deliver() { # commit
  pushed=1
  AIP_GIT_SOURCE=$work/clone "$repo/scripts/local/git.sh" push "$1" main
  kubectl -n argocd annotate application example argocd.argoproj.io/refresh=normal --overwrite >/dev/null
}
# Argo CD reports the delivered commit and the health matches the expectation
is() { # healthy|unhealthy commit
  local now
  now=$(state) || return 1
  [[ $now == Synced/*/"$2" ]] || return 1
  if [[ $1 == healthy ]]; then [[ $now == Synced/Healthy/* ]]; else [[ $now != Synced/Healthy/* ]]; fi
}
until_is() { # seconds description healthy|unhealthy commit
  local deadline=$((SECONDS + $1))
  until is "$3" "$4"; do
    ((SECONDS < deadline)) || fail "$2, state $(state || true)"
    sleep 1
  done
}

deliver "$start"
until_is 300 "the application is not Healthy before the test" healthy "$start"
deliver "$broken"
until_is 300 "the broken release did not arrive" unhealthy "$broken"

began=$SECONDS
deliver "$reverted"
until_is "$limit" "rollback did not finish in $limit seconds" healthy "$reverted"
kubectl -n example rollout status deployment/example --timeout="${limit}s" >/dev/null || fail "rollback: the Deployment did not finish"
took=$((SECONDS - began))
((took <= limit)) || fail "rollback took $took seconds, the limit is $limit"
echo "PASS: rollback took $took seconds (limit $limit)"
