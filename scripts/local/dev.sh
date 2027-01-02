#!/usr/bin/env bash
# make dev: builds the changed images into the local registry, signs them and deploys the current branch
set -euo pipefail
umask 077

repo=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
profile=${PROFILE:-local}
die() { echo "dev.sh: $*" >&2; exit 1; }
case $profile in
  local | local-lite) ;;
  *) die "make dev works with local and local-lite, not $profile" ;;
esac
export PROFILE=$profile
cluster=${AIP_CLUSTER:-ai-platform-local}
export KUBECONFIG=$repo/.local/$cluster/kubeconfig
[[ -f $KUBECONFIG ]] || die "no $KUBECONFIG, run make local first"
for tool in docker cosign kubectl git python3; do
  command -v "$tool" >/dev/null || die "$tool is not installed (run through mise exec)"
done

# created once on this computer; the password is empty because .local/ is private and outside Git
keys=$repo/.local/cosign
if [[ ! -f $keys/dev.key ]]; then
  mkdir -p "$keys"
  chmod 700 "$keys"
  COSIGN_PASSWORD='' cosign generate-key-pair --output-key-prefix "$keys/dev" >/dev/null
  chmod 600 "$keys/dev.key"
fi

[[ -z $(git -C "$repo" status --porcelain) ]] || echo "dev.sh: uncommitted changes are not deployed: Argo CD reads the last commit" >&2

# the model image of the cluster keeps the tag its application names
"$repo/scripts/local/up.sh" model-image
[[ $profile != local ]] || "$repo/scripts/local/chat-images.sh" publish

# without origin/main every image is built
base=$(git -C "$repo" rev-parse --verify -q origin/main || true)
images=$(cd "$repo" && python3 scripts/ci/changed-images.py --base "$base" --merge-base)
COSIGN_PASSWORD='' "$repo/scripts/ci/image.sh" --images "$images" --out "$repo/.local/dev-images" --key "$keys/dev.key"

"$repo/scripts/local/git.sh" push HEAD main
kubectl apply -f "$repo/clusters/$profile/root.yaml"
kubectl -n argocd annotate applications --all argocd.argoproj.io/refresh=normal --overwrite
echo "dev.sh: $(git -C "$repo" rev-parse --abbrev-ref HEAD) is delivered, images are listed in .local/dev-images/images.txt"
