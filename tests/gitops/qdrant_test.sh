#!/usr/bin/env bash
# Checks the Qdrant chart without a cluster; the chart archive comes from the Qdrant Helm repository.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/../.."

fail() {
  echo "FAIL: $*" >&2
  exit 1
}

chart=platform/data/qdrant
for file in "$chart"/{Chart.yaml,Chart.lock,values.yaml,network-policy.yaml,README.md,templates/network-policy.yaml}; do
  [[ -f "$file" ]] || fail "$file: missing"
done

version=1.21.0
sha256=9094d2b544dc3a84b927980eb004d14deb5800d7fdd8f482593396cd11da6aba
repo=https://qdrant.github.io/qdrant-helm
for file in Chart.yaml Chart.lock; do
  grep -Eq "^ *(- )?version: $version\$" "$chart/$file" || fail "$file: chart version is not $version"
done

mkdir -p .local
work="$(mktemp -d "$PWD/.local/qdrant-test.XXXXXX")"
trap 'rm -rf "${work:?}"' EXIT
cp -R "$chart" "$work/chart"
mkdir -p "$work/pulled" "$work/docs"
helm pull qdrant --repo "$repo" --version "$version" --destination "$work/pulled" >/dev/null
echo "$sha256  $work/pulled/qdrant-$version.tgz" | sha256sum --check --quiet || fail "the chart archive changed"
mkdir -p "$work/chart/charts"
cp "$work/pulled/qdrant-$version.tgz" "$work/chart/charts/"

out="$work/rendered.yaml"
helm template qdrant "$work/chart" --namespace qdrant --skip-tests >"$out"
awk -v dir="$work/docs" '/^---/ { n++; next } { print > (dir "/" n+0) }' "$out"
docs() {
  grep -lx "kind: $1" "$work"/docs/* || true
}

mapfile -t sets < <(docs StatefulSet)
((${#sets[@]} == 1)) || fail "want one StatefulSet, got ${#sets[@]}"
set="${sets[0]}"
for want in 'replicas: 1$' 'runAsNonRoot: true' 'readOnlyRootFilesystem: true' 'allowPrivilegeEscalation: false' \
  'type: RuntimeDefault' '- ALL$' 'serviceAccountName: qdrant$' 'volumeClaimTemplates:' \
  'image: "?docker\.io/qdrant/qdrant:v1\.21\.0-unprivileged@sha256:[0-9a-f]{64}"?$' \
  'name: QDRANT__SERVICE__API_KEY' 'name: QDRANT__SERVICE__READ_ONLY_API_KEY'; do
  grep -Eq -- "$want" "$set" || fail "StatefulSet: no $want"
done
[[ "$(grep -c 'secretKeyRef:' "$set")" == 2 ]] || fail "both API keys must come from a Secret"
[[ -z "$(docs Secret)$(docs Ingress)" ]] || fail "the chart must not create a Secret or an Ingress"

mapfile -t accounts < <(docs ServiceAccount)
((${#accounts[@]} == 1)) || fail "want one ServiceAccount, got ${#accounts[@]}"
grep -qx 'automountServiceAccountToken: false' "${accounts[0]}" || fail "the pod must not get a token"

mapfile -t policies < <(docs NetworkPolicy)
((${#policies[@]} == 1)) || fail "want one NetworkPolicy, got ${#policies[@]}"
policy="${policies[0]}"
grep -q 'policyTypes: \[Ingress, Egress\]' "$policy" || fail "both directions must be restricted"
grep -q 'egress: \[\]' "$policy" || fail "Qdrant needs no egress"
[[ "$(grep -c 'kubernetes.io/metadata.name:' "$policy")" == 2 ]] || fail "only the indexer and search may connect"
grep -Eq 'port: 633[45]' "$policy" && fail "only the REST port is open"

# The chart renders an empty initContainers key; the API server drops it, Kyverno CLI errors on it.
if grep -q '^ *- ' <(grep -A1 '^ *initContainers:$' "$set"); then fail "unexpected init container"; fi
sed '/^ *initContainers:$/d' "$set" >"$work/pods.yaml"
for rule in policies/images/public-images.yaml policies/pods/*.yaml policies/secrets/secrets-in-env.yaml; do
  kyverno apply "$rule" --resource "$work/pods.yaml" >"$work/kyverno.log" 2>&1 || fail "$rule: $(cat "$work/kyverno.log")"
  grep -Eq 'pass: [1-9][0-9]*, fail: 0, warn: 0, error: 0' "$work/kyverno.log" || fail "$rule did not check the pod"
done

echo "PASS: Qdrant"
