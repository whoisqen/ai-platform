#!/usr/bin/env bash
# Перевіряє чарт KEDA без кластера; архів чарта завантажується з репозиторію KEDA.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/../.."

fail() {
  echo "FAIL: $*" >&2
  exit 1
}

chart=platform/gpu/keda
for file in "$chart"/{Chart.yaml,Chart.lock,values.yaml,network-policy.yaml,README.md,templates/network-policy.yaml}; do
  [[ -f "$file" ]] || fail "$file: немає файлу сервісу"
done

version=2.21.2
sha256=29e054e2e65804f60c2dc988c0f0f3963217f36785051d558ef7933b806cb622
repo=https://kedacore.github.io/charts
for file in Chart.yaml Chart.lock; do
  grep -Eq "^ *(- )?version: $version\$" "$chart/$file" || fail "$file: версія чарта не $version"
done

mkdir -p .local
work="$(mktemp -d "$PWD/.local/keda-test.XXXXXX")"
trap 'rm -rf "$work"' EXIT
cp -R "$chart" "$work/chart"
rm -rf "$work/chart/charts"
mkdir "$work/chart/charts" "$work/docs"
helm pull keda --repo "$repo" --version "$version" --destination "$work/chart/charts" >/dev/null
echo "$sha256  $work/chart/charts/keda-$version.tgz" | sha256sum --check --quiet || fail "архів чарта змінився"

out="$work/rendered.yaml"
helm template keda "$work/chart" --namespace keda --include-crds >"$out"

# Кожен документ рендеру в окремому файлі.
awk -v dir="$work/docs" '/^---/ { n++; next } { print > (dir "/" n+0) }' "$out"
docs() {
  grep -lx "kind: $1" "$work"/docs/* || true
}

mapfile -t deployments < <(docs Deployment)
((${#deployments[@]} == 3)) || fail "очікується 3 Deployment, є ${#deployments[@]}"
for doc in "${deployments[@]}"; do
  name="$(grep -m1 '^  name:' "$doc")"
  for want in 'replicas: 1$' 'runAsNonRoot: true' 'readOnlyRootFilesystem: true' \
    'allowPrivilegeEscalation: false' 'type: RuntimeDefault' '- ALL$' 'requests:' 'limits:' \
    'enableServiceLinks: false' 'image: "?ghcr\.io/kedacore/[a-z-]+:2\.21\.2@sha256:[0-9a-f]{64}"?$'; do
    grep -Eq -- "$want" "$doc" || fail "$name: немає $want"
  done
  if grep -Eq 'privileged: true|hostNetwork: true|hostPath:' "$doc"; then fail "$name: доступ до вузла"; fi
done

# Права: без довільних ресурсів, видачі токенів і читання секретів усього кластера.
mapfile -t cluster_roles < <(docs ClusterRole)
((${#cluster_roles[@]} > 0)) || fail "немає ClusterRole"
if grep -Eq "^ *- [\"']?\*(/scale)?[\"']?\$|resources: .*\*" "${cluster_roles[@]}"; then fail "ClusterRole з довільними правами"; fi
if grep -Eq '^ *- [\"'\'']?(secrets|serviceaccounts/token)[\"'\'']?$' "${cluster_roles[@]}"; then
  fail "ClusterRole дає секрети або токени"
fi
grep -q 'aggregate-to-' "$out" && fail "права KEDA додано до стандартних ролей"
grep -q 'audience: "vault"\|serviceAccountToken:' "${deployments[@]}" && fail "оператору видано зайвий токен для Vault"
grep -q 'enable-prometheus-metrics=true' "$out" || fail "метрики оператора вимкнені"

mapfile -t policies < <(docs NetworkPolicy)
((${#policies[@]} == 3)) || fail "очікується 3 NetworkPolicy, є ${#policies[@]}"
for app in keda-operator keda-operator-metrics-apiserver keda-admission-webhooks; do
  matched=0
  for doc in "${policies[@]}"; do
    grep -qx "      app: $app" < <(grep -A2 '^  podSelector:' "$doc") && matched=$((matched + 1))
  done
  ((matched == 1)) || fail "$app: політик $matched замість однієї"
  grep -qx "        app: $app" "${deployments[@]}" || fail "$app: немає пода з такою міткою"
done
for doc in "${policies[@]}"; do
  grep -q 'policyTypes: \[Ingress, Egress\]' "$doc" || fail "політика не обмежує обидва напрямки"
done

# Політика образів перевіряє всі три Deployment і відхиляє образ без digest.
policy=policies/images/public-images.yaml
for doc in "${deployments[@]}"; do
  echo ---
  cat "$doc"
done >"$work/deployments.yaml"
kyverno apply "$policy" --resource "$work/deployments.yaml" >"$work/allowed.log" 2>&1 ||
  fail "образи відхилено: $(cat "$work/allowed.log")"
grep -Eq 'pass: 3, fail: 0, warn: 0, error: 0, skip: 0' "$work/allowed.log" ||
  fail "політика образів не перевірила всі образи: $(cat "$work/allowed.log")"
sed -E 's/@sha256:[0-9a-f]{64}//' "$work/deployments.yaml" >"$work/tag-only.yaml"
if kyverno apply "$policy" --resource "$work/tag-only.yaml" >"$work/denied.log" 2>&1; then
  fail "образ без digest не відхилено"
fi
grep -Eq 'fail: [1-9]' "$work/denied.log" || fail "відмова не від політики: $(cat "$work/denied.log")"

echo "PASS: KEDA"
