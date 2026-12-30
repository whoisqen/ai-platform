#!/usr/bin/env bash
# Checks the image policy exceptions of each profile with really signed images; needs Docker, cosign, kyverno and the network.
set -euo pipefail

repo=$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)
export PROFILE=ci AIP_CLUSTER=ai-platform-policy-test AIP_CACHE=ai-platform-policy-test
subnet=${AIP_TEST_SUBNET:-10.231.59.0/24}
registry=${subnet%.0/24}.230:5000
# the address written in the policy files
policy_registry=10.5.0.230:5000
placeholder=__SIGNER_PUBLIC_KEY__
busybox=docker.io/library/busybox:1.37@sha256:5b0da975d434fb4475a57a353c505122dffbe8b066b7414a3a4391e20bc41028

fail() { echo "FAIL: $*" >&2; exit 1; }
ok() { echo "ok: $*"; }

for profile in local ci; do
  [[ -f $repo/clusters/$profile/image-policies.yaml ]] || fail "clusters/$profile/image-policies.yaml is missing"
done
for profile in prod local-lite; do
  [[ ! -e $repo/clusters/$profile/image-policies.yaml ]] || fail "$profile must have no exceptions"
done
! grep -Eq '^\s+key:' "$repo/policies/images/own-images.yaml" || fail "the base policy trusts a key"
for tool in docker cosign kyverno curl jq python3; do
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

sample() { # name
  mkdir "$work/$1"
  printf 'FROM %s\nRUN echo %s >/sample\n' "$busybox" "$1" >"$work/$1/Dockerfile"
  jq -nc --arg name "$1" --arg context "$work/$1" '[{name: $name, context: $context}]'
}
COSIGN_PASSWORD='' cosign generate-key-pair --output-key-prefix "$work/developer" >/dev/null 2>&1
"$repo/scripts/ci/image.sh" --images "$(sample by-developer)" --out "$work/dev" --key "$work/developer.key" >/dev/null
"$repo/scripts/ci/image.sh" --images "$(sample by-ci)" --out "$work/temporary" >/dev/null
read -r _ by_developer <"$work/dev/images.txt"
read -r _ by_ci <"$work/temporary/images.txt"
push=$("$repo/scripts/local/registry.sh" push-address)
docker build --quiet --provenance=false -t "$push/unsigned:1" "$work/by-ci" >/dev/null
echo 'RUN echo other >/other' >>"$work/by-ci/Dockerfile"
docker build --quiet --provenance=false -t "$push/unsigned:1" "$work/by-ci" >/dev/null
docker push --quiet "$push/unsigned:1" >/dev/null
digest=$(curl -fsSI -H 'Accept: application/vnd.oci.image.manifest.v1+json, application/vnd.docker.distribution.manifest.v2+json' \
  "http://$push/v2/unsigned/manifests/1" | tr -d '\r' | awk -F': ' 'tolower($1) == "docker-content-digest" {print $2}')
docker rmi "$push/unsigned:1" >/dev/null
unsigned=$registry/unsigned@$digest

# The set of a profile: the base policies, replaced by name and extended by clusters/<profile>/image-policies.yaml.
policy_set() { # profile public-key-file
  python3 - "$repo" "$1" "$2" "$placeholder" "$policy_registry" "$registry" <<'PY'
import pathlib, sys, yaml

repo, profile, key_file, placeholder, written, actual = sys.argv[1:]
repo = pathlib.Path(repo)
policies = {}
for path in [*sorted((repo / "policies" / "images").glob("*.yaml")), repo / "clusters" / profile / "image-policies.yaml"]:
    if path.is_file():
        for doc in yaml.safe_load_all(path.read_text(encoding="utf-8")):
            policies[doc["metadata"]["name"]] = doc
for doc in policies.values():
    for attestor in doc["spec"].get("attestors", []):
        key = attestor["cosign"].get("key")
        if key and key_file != "-":
            assert key["data"] == placeholder, "the key is not the placeholder"
            key["data"] = pathlib.Path(key_file).read_text(encoding="utf-8")
print(yaml.safe_dump_all(policies.values()).replace(written, actual))
PY
}

# expect profile key image pass|<name of the rejecting policy> description
expect() {
  local profile=$1 key=$2 image=$3 want=$4 what=$5 output status=0
  policy_set "$profile" "$key" >"$work/policies.yaml"
  printf 'apiVersion: v1\nkind: Pod\nmetadata:\n  name: probe\nspec:\n  containers:\n    - name: app\n      image: %s\n' "$image" >"$work/pod.yaml"
  output=$(DOCKER_CONFIG=$work kyverno apply "$work/policies.yaml" --resource "$work/pod.yaml" --registry 2>&1) || status=$?
  if [[ $want == pass ]]; then
    { ((status == 0)) && grep -Eq 'pass: [1-9][0-9]*, fail: 0, warn: 0, error: 0' <<<"$output"; } || fail "$what: $output"
  else
    grep -Eq "policy $want -> .* failed" <<<"$output" || fail "$what: not rejected by $want: $output"
  fi
  ok "$what"
}

developer=$work/dev/signer.pub ci=$work/temporary/signer.pub
expect local "$developer" "$by_developer" pass "local accepts the developer key"
expect local "$developer" "$by_ci" local-images "local rejects the key of ci"
expect local "$developer" "$unsigned" local-images "local rejects an unsigned image of the local registry"
expect local "$developer" "$registry/by-developer:latest" public-images "local rejects a tag"
expect local - "$by_developer" local-images "local without a key rejects everything of the registry"
expect ci "$ci" "$by_ci" pass "ci accepts its temporary key"
expect ci "$ci" "$by_developer" ci-images "ci rejects the developer key"
expect ci "$ci" "$unsigned" ci-images "ci rejects an unsigned image"
for profile in prod local-lite; do
  expect "$profile" "$developer" "$by_developer" public-images "$profile rejects the developer key and the local registry"
  expect "$profile" "$ci" "$by_ci" public-images "$profile rejects the key of ci and the temporary registry"
done

# An exception adds the registry and changes nothing else.
python3 - "$repo" "$policy_registry" <<'PY' || fail "an exception changes more than the registry"
import pathlib, sys, yaml

repo, registry = pathlib.Path(sys.argv[1]), sys.argv[2]
base = yaml.safe_load((repo / "policies" / "images" / "public-images.yaml").read_text(encoding="utf-8"))
for profile in ("local", "ci"):
    docs = list(yaml.safe_load_all((repo / "clusters" / profile / "image-policies.yaml").read_text(encoding="utf-8")))
    (override,) = [d for d in docs if d["metadata"]["name"] == "public-images"]
    prefixes = next(v for v in override["spec"]["variables"] if v["name"] == "prefixes")
    added = f", '{registry}/'"
    assert added in prefixes["expression"], profile
    prefixes["expression"] = prefixes["expression"].replace(added, "")
    assert override == base, profile
    assert {d["metadata"]["name"] for d in docs} == {"public-images", f"{profile}-images"}, profile
PY
ok "the exceptions only add the registry of the profile"
echo "PASS: image policy profiles"
