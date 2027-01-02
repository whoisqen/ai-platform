#!/usr/bin/env bash
# Images of the local chat demo in the local registry: tag <name> | publish; the tag is a hash of the build inputs.
set -euo pipefail

repo=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
die() { echo "chat-images.sh: $*" >&2; exit 1; }

context_of() {
  case $1 in
    indexer | mcp-servers) echo "apps/$1" ;;
    demo-data) echo images/demo-data ;;
    *) die "unknown image: $1 (indexer, mcp-servers, demo-data)" ;;
  esac
}

tag() {
  local context inputs
  context=$(context_of "$1")
  case $1 in
    demo-data) inputs=(Dockerfile documents questions) ;;
    *) inputs=(Dockerfile go.mod go.sum cmd internal) ;;
  esac
  printf 'src-%s\n' "$(cd "$repo/$context" && find "${inputs[@]}" -type f -print0 | LC_ALL=C sort -z | xargs -0 sha256sum | sha256sum | cut -c1-12)"
}

publish() {
  local name push_address version reference context
  push_address=$("$repo/scripts/local/registry.sh" push-address)
  for name in indexer mcp-servers demo-data; do
    version=$(tag "$name")
    context=$repo/$(context_of "$name")
    if curl -fsS -o /dev/null -H 'Accept: application/vnd.oci.image.index.v1+json' -H 'Accept: application/vnd.oci.image.manifest.v1+json' \
      -H 'Accept: application/vnd.docker.distribution.manifest.v2+json' "http://$push_address/v2/$name/manifests/$version" 2>/dev/null; then
      echo "$name:$version is already in the registry"
      continue
    fi
    reference=$push_address/$name:$version
    docker build -t "$reference" "$context"
    docker push --quiet "$reference" >/dev/null
    docker rmi "$reference" >/dev/null
  done
}

case ${1:-} in
  tag) tag "${2:-}" ;;
  publish) publish ;;
  *) die "usage: chat-images.sh tag <name> | publish" ;;
esac
