#!/usr/bin/env bash
# Builds and signs a sample image with image.sh in a temporary registry; needs Docker, cosign and the network.
set -euo pipefail

repo=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
export PROFILE=ci AIP_CLUSTER=ai-platform-image-test AIP_CACHE=ai-platform-image-test
subnet=${AIP_TEST_SUBNET:-10.231.58.0/24}
registry=${subnet%.0/24}.230:5000
script=$repo/scripts/ci/image.sh
busybox=docker.io/library/busybox:1.37@sha256:5b0da975d434fb4475a57a353c505122dffbe8b066b7414a3a4391e20bc41028

fail() { echo "FAIL: $*" >&2; exit 1; }
ok() { echo "ok: $*"; }

[[ -x $script ]] || fail "scripts/ci/image.sh is missing"
for tool in docker cosign curl jq; do
  command -v "$tool" >/dev/null || fail "$tool is not installed"
done
! docker network inspect "$AIP_CLUSTER" >/dev/null 2>&1 || fail "network $AIP_CLUSTER already exists"

work=$(mktemp -d)
cleanup() {
  docker ps -aq --filter "label=ai-platform.cluster=$AIP_CLUSTER" | xargs -r docker rm -f >/dev/null
  docker volume rm "$AIP_CACHE-registry" >/dev/null 2>&1 || true
  docker network rm "$AIP_CLUSTER" >/dev/null 2>&1 || true
  rm -rf "${work:?}"
}
trap cleanup EXIT
docker network create --subnet "$subnet" "$AIP_CLUSTER" >/dev/null

mkdir "$work/context"
printf 'FROM %s\nRUN echo sample >/sample\n' "$busybox" >"$work/context/Dockerfile"
images=$(jq -nc --arg context "$work/context" '[{name: "sample", context: $context}]')

"$script" --images "$images" --out "$work/first"
read -r name reference <"$work/first/images.txt"
[[ $name == sample && $reference =~ ^"$registry"/sample@sha256:[0-9a-f]{64}$ ]] || fail "unexpected line: $name $reference"
ok "the reference uses the address of the cluster network and a digest"

verify() { cosign verify --key "$1" --insecure-ignore-tlog=true "$reference" >/dev/null 2>&1; }
verify "$work/first/signer.pub" || fail "the signature is not valid for the published key"
ok "the image read from the cluster network is signed"

[[ -z $(grep -rl 'PRIVATE KEY' "$work/first" || true) ]] || fail "a private key is left in the output"
"$script" --images "$images" --out "$work/second"
! cmp -s "$work/first/signer.pub" "$work/second/signer.pub" || fail "the key is not temporary"
ok "every run has its own key and keeps no private part"

COSIGN_PASSWORD='' cosign generate-key-pair --output-key-prefix "$work/developer" >/dev/null 2>&1
! verify "$work/developer.pub" || fail "a foreign key verifies the signature"
"$script" --images "$images" --out "$work/third" --key "$work/developer.key"
read -r name reference <"$work/third/images.txt"
cmp -s "$work/developer.pub" "$work/third/signer.pub" || fail "--key: another public key is published"
verify "$work/developer.pub" || fail "--key: the image is not signed with the given key"
ok "--key signs with an existing key"

"$script" --images '[]' --out "$work/empty"
[[ -f $work/empty/images.txt && ! -s $work/empty/images.txt ]] || fail "no images must give an empty list"
! "$script" --images '[{"name": "../x", "context": "."}]' --out "$work/bad" >/dev/null 2>&1 || fail "a bad image name is accepted"
ok "empty and invalid input"
echo "PASS: image.sh"
