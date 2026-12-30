#!/usr/bin/env bash
# Builds images into the temporary registry and signs them: image.sh --images JSON --out DIR [--key cosign.key]
set -euo pipefail

repo=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
export PROFILE=${PROFILE:-ci}
registry_sh=$repo/scripts/local/registry.sh
accept='application/vnd.oci.image.index.v1+json, application/vnd.oci.image.manifest.v1+json, application/vnd.docker.distribution.manifest.v2+json, application/vnd.docker.distribution.manifest.list.v2+json'

die() { echo "image.sh: $*" >&2; exit 1; }
usage() { die "usage: image.sh --images JSON --out DIR [--key cosign.key]"; }

images='' out='' key=''
while (($#)); do
  [[ $# -ge 2 ]] || usage
  case $1 in
    --images) images=$2 ;;
    --out) out=$2 ;;
    --key) key=$2 ;;
    *) usage ;;
  esac
  shift 2
done
[[ -n $images && -n $out ]] || usage
for tool in docker cosign curl jq; do
  command -v "$tool" >/dev/null || die "$tool is not installed (run through mise exec)"
done
# the input has the format of changed-images.py
list=$(jq -r 'if all(.[]; .name | test("^[a-z0-9]+([._-][a-z0-9]+)*$")) then .[] | "\(.name) \(.context)"
  else error("invalid image name") end' <<<"$images") || die "invalid list of images: $images"
mkdir -p "$out"
: >"$out/images.txt"
[[ -n $list ]] || exit 0

temporary=$(mktemp -d)
trap 'rm -rf "${temporary:?}"' EXIT
export COSIGN_PASSWORD=${COSIGN_PASSWORD:-}
if [[ -z $key ]]; then
  cosign generate-key-pair --output-key-prefix "$temporary/signer" >/dev/null 2>&1 || die "cannot create a key"
  key=$temporary/signer.key
fi
[[ -f $key ]] || die "no key file: $key"
cosign public-key --key "$key" >"$out/signer.pub" || die "cannot read the key $key"

"$registry_sh" start >/dev/null
pull=$("$registry_sh" address)
push=$("$registry_sh" push-address)
tag=build-$(date +%s)-$RANDOM

while read -r name context; do
  [[ $context == /* ]] || context=$repo/$context
  [[ -f $context/Dockerfile ]] || die "no Dockerfile in $context"
  docker build --quiet --provenance=false -t "$push/$name:$tag" "$context" >/dev/null
  docker push --quiet "$push/$name:$tag" >/dev/null
  # the digest the registry serves, which can differ from the local one
  digest=$(curl -fsSI -H "Accept: $accept" "http://$push/v2/$name/manifests/$tag" |
    tr -d '\r' | awk -F': ' 'tolower($1) == "docker-content-digest" {print $2}')
  [[ $digest == sha256:* ]] || die "the registry returned no digest for $name"
  # no public transparency log: the key lives only for this run or on this computer
  cosign sign --key "$key" --yes --tlog-upload=false --use-signing-config=false "$push/$name@$digest" >/dev/null 2>"$temporary/sign.log" ||
    die "cannot sign $name: $(cat "$temporary/sign.log")"
  docker rmi "$push/$name:$tag" >/dev/null
  echo "$name $pull/$name@$digest" >>"$out/images.txt"
done <<<"$list"
cat "$out/images.txt"
