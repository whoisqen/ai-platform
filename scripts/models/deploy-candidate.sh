#!/usr/bin/env bash
# Opens the pull request that deploys the new version next to the previous one, at share 0, before the canary starts.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/../.."

canary=apps/gateway/canary.yaml
stable=clusters/local/apps/local-simulator.yaml
template=clusters/local/apps/local-simulator-next.yaml

fail() {
  echo "deploy-candidate: $2" >&2
  exit "$1"
}

name=${1:-}
[[ $# == 1 && ${#name} -le 63 && $name =~ ^[a-z0-9]([a-z0-9-]*[a-z0-9])?$ ]] || fail 2 "usage: deploy-candidate.sh <catalog entry of serving/catalog/local>"
app=clusters/local/apps/$name.yaml

[[ -z $(git status --porcelain -- "$canary" "$stable" "$app") ]] || fail 1 "$canary, $stable or $app has uncommitted changes"
branch=release/candidate-$name
! git rev-parse -q --verify "refs/heads/$branch" >/dev/null || fail 1 "branch $branch already exists"
git fetch -q origin main

main_file() {
  git show "origin/main:$1"
}

! grep -qx "  stable: $name" <(main_file "$canary") || fail 1 "$name is the previous release"
grep -qx "name: $name" <(main_file "serving/catalog/local/$name.yaml" 2>/dev/null) || fail 1 "no catalog record serving/catalog/local/$name.yaml named $name on main"
# One release at a time: a running canary has a share or holds the previous replica.
{ grep -qx '  share: 0' <(main_file "$canary") && grep -qE '^ *canaryHold: false$' <(main_file "$stable"); } || fail 1 "a release is already running"
git switch -q -c "$branch" origin/main

if [[ ! -e $app ]]; then
  sed -e "1s/.*/# The new version in canary (scripts\/models\/deploy-candidate.sh)./" -e "s/local-simulator-next/$name/g" "$template" >"$app"
fi
sed -i -E "s/^(  candidate: ).*$/\1$name/" "$canary"
sed -i -E "s/^( *canaryHold: )false$/\1true/" "$stable"

git add -- "$canary" "$stable" "$app"
git commit -q -m "release: deploy candidate $name" -- "$canary" "$stable" "$app"
git push -q -u origin "$branch"
gh pr create --base main --head "$branch" --title "release: deploy candidate $name" \
  --body "Deploys $name at share 0 and holds the previous replica (docs/model-release.md). Then run the model-release workflow."
