#!/usr/bin/env bash
# Opens the pull request that moves the canary: 10 starts it, 100 gives all traffic, end releases the previous replica.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/../.."

canary=apps/gateway/canary.yaml
stable=clusters/local/apps/local-simulator.yaml

fail() {
  echo "promote: $2" >&2
  exit "$1"
}

step=${1:-}
case "$step" in
  10 | 100) hold=true ;;
  end) hold=false ;;
  *) fail 2 "usage: promote.sh 10|100|end" ;;
esac

[[ -z $(git status --porcelain -- "$canary" "$stable") ]] || fail 1 "$canary or $stable has uncommitted changes"
branch=release/canary-$step
! git rev-parse -q --verify "refs/heads/$branch" >/dev/null || fail 1 "branch $branch already exists"
git fetch -q origin main
# The previous replica stays until the canary is over (FR-005).
! { [[ $step == end ]] && grep -qx '  share: 10' <(git show "origin/main:$canary"); } || fail 1 "the share is 10: move to 100 or roll back first"
git switch -q -c "$branch" origin/main

[[ $step == end ]] || sed -i -E "s/^(  share: )[0-9]+$/\1$step/" "$canary"
sed -i -E "s/^( *canaryHold: )(true|false)$/\1$hold/" "$stable"
! git diff --quiet -- "$canary" "$stable" || fail 1 "nothing to change for step $step"

git commit -q -m "release: canary $step" -- "$canary" "$stable"
git push -q -u origin "$branch"
gh pr create --base main --head "$branch" --title "release: canary $step" --body "Canary step $step of the model release (docs/model-release.md)."
