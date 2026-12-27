#!/usr/bin/env bash
# Перевіряє опубліковані образи: анонімний доступ, amd64 і arm64, підпис Cosign і SBOM.
# Без аргументів: усі образи з images/ і apps/ за тегом IMAGE_TAG.
set -euo pipefail

repository="${REPOSITORY:-whoisqen/ai-platform}"
registry="${IMAGE_REGISTRY:-ghcr.io/$repository}"
tag="${IMAGE_TAG:-main}"
root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"

die() {
  echo "Помилка: $*" >&2
  exit 1
}

for tool in cosign crane jq; do
  command -v "$tool" >/dev/null || die "немає програми $tool"
done

refs=("$@")
if [ "${#refs[@]}" -eq 0 ]; then
  for dockerfile in "$root"/images/*/Dockerfile "$root"/apps/*/Dockerfile; do
    [ -f "$dockerfile" ] || continue
    refs+=("$registry/$(basename "$(dirname "$dockerfile")"):$tag")
  done
fi
[ "${#refs[@]}" -gt 0 ] || die "немає жодного образу з Dockerfile в images/ чи apps/"

# Порожні облікові дані: образ має завантажуватися без входу в реєстр.
anonymous="$(mktemp -d)"
trap 'rm -rf "$anonymous"' EXIT
export DOCKER_CONFIG="$anonymous" XDG_RUNTIME_DIR="$anonymous"
unset REGISTRY_AUTH_FILE

# Репозиторій і гілка потрібні: спільний workflow може викликати й чужий репозиторій.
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
    echo "  $ref: образ недоступний без входу в реєстр"
    return 1
  }
  manifest="$(crane manifest "$name@$digest")" || return 1

  cosign verify "${signer[@]}" "$name@$digest" >/dev/null || {
    echo "  $ref: немає чинного підпису індексу"
    status=1
  }

  for arch in amd64 arm64; do
    child="$(jq -r --arg arch "$arch" \
      'first(.manifests[]? | select(.platform.os == "linux" and .platform.architecture == $arch) | .digest) // empty' \
      <<<"$manifest")"
    if [ -z "$child" ]; then
      echo "  $ref: немає linux/$arch"
      status=1
      continue
    fi
    cosign verify "${signer[@]}" "$name@$child" >/dev/null || {
      echo "  $ref: немає чинного підпису linux/$arch"
      status=1
    }
    cosign verify-attestation "${signer[@]}" --type spdxjson "$name@$child" >/dev/null || {
      echo "  $ref: немає підписаного SBOM для linux/$arch"
      status=1
    }
  done
  return "$status"
}

failed=0
for ref in "${refs[@]}"; do
  echo "Перевірка $ref"
  if verify_image "$ref"; then
    echo "  пройдено"
  else
    failed=$((failed + 1))
  fi
done

[ "$failed" -eq 0 ] || die "не пройшли перевірку: $failed із ${#refs[@]}"
echo "Усі образи пройшли перевірку: ${#refs[@]}"
