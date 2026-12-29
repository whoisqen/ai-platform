#!/usr/bin/env bash
# Verifies published images: anonymous access, amd64 and arm64, Cosign signature and SBOM.
# Without arguments: all images from images/ and apps/ by the IMAGE_TAG tag.
set -euo pipefail

repository="${REPOSITORY:-whoisqen/ai-platform}"
registry="${IMAGE_REGISTRY:-ghcr.io/$repository}"
tag="${IMAGE_TAG:-main}"
root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"

die() {
  echo "Error: $*" >&2
  exit 1
}

for tool in cosign crane jq; do
  command -v "$tool" >/dev/null || die "program $tool is missing"
done

refs=("$@")
if [ "${#refs[@]}" -eq 0 ]; then
  for dockerfile in "$root"/images/*/Dockerfile "$root"/apps/*/Dockerfile; do
    [ -f "$dockerfile" ] || continue
    refs+=("$registry/$(basename "$(dirname "$dockerfile")"):$tag")
  done
fi
[ "${#refs[@]}" -gt 0 ] || die "no image with a Dockerfile in images/ or apps/"

# Empty credentials: the image must be pullable without logging in to the registry.
anonymous="$(mktemp -d)"
trap 'rm -rf "$anonymous"' EXIT
export DOCKER_CONFIG="$anonymous" XDG_RUNTIME_DIR="$anonymous"
unset REGISTRY_AUTH_FILE

# Repository and branch are required: a foreign repository can call a shared workflow too.
signer=(
  --certificate-identity "https://github.com/$repository/.github/workflows/image.yml@refs/heads/main"
  --certificate-oidc-issuer https://token.actions.githubusercontent.com
  --certificate-github-workflow-repository "$repository"
  --certificate-github-workflow-ref refs/heads/main
)

verify_image() {
  local ref="$1" name digest manifest arch child status=0
  name="${ref%@*}"
  [[ "${name##*/}" != *:* ]] || name="${name%:*}"

  digest="$(crane digest "$ref")" || {
    echo "  $ref: image is not available without logging in to the registry"
    return 1
  }
  manifest="$(crane manifest "$name@$digest")" || return 1

  cosign verify "${signer[@]}" "$name@$digest" >/dev/null || {
    echo "  $ref: no valid index signature"
    status=1
  }

  for arch in amd64 arm64; do
    child="$(jq -r --arg arch "$arch" \
      'first(.manifests[]? | select(.platform.os == "linux" and .platform.architecture == $arch) | .digest) // empty' \
      <<<"$manifest")"
    if [ -z "$child" ]; then
      echo "  $ref: linux/$arch is missing"
      status=1
      continue
    fi
    cosign verify "${signer[@]}" "$name@$child" >/dev/null || {
      echo "  $ref: no valid signature for linux/$arch"
      status=1
    }
    cosign verify-attestation "${signer[@]}" --type spdxjson "$name@$child" >/dev/null || {
      echo "  $ref: no signed SBOM for linux/$arch"
      status=1
    }
  done
  return "$status"
}

failed=0
for ref in "${refs[@]}"; do
  echo "Checking $ref"
  if verify_image "$ref"; then
    echo "  passed"
  else
    failed=$((failed + 1))
  fi
done

[ "$failed" -eq 0 ] || die "failed verification: $failed of ${#refs[@]}"
echo "All images passed verification: ${#refs[@]}"
