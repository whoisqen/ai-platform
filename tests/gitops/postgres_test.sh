#!/usr/bin/env bash
# Перевіряє чарт оператора PostgreSQL без кластера; архів чарта завантажується з репозиторію CloudNativePG.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/../.."

fail() {
  echo "FAIL: $*" >&2
  exit 1
}

chart=platform/data/postgres
for file in "$chart"/{Chart.yaml,Chart.lock,values.yaml,network-policy.yaml,README.md,templates/network-policy.yaml}; do
  [[ -f "$file" ]] || fail "$file: немає файлу сервісу"
done

version=0.30.0
sha256=993da831f6ef8dd38b8d22da88a4c21fc4d5a520c02a1ceee4cde4f593e77c3c
repo=https://cloudnative-pg.github.io/charts
for file in Chart.yaml Chart.lock; do
  grep -Eq "^ *(- )?version: $version\$" "$chart/$file" || fail "$file: версія чарта не $version"
done

# CloudNativePG 1.31 підтримує Kubernetes 1.35-1.37.
kube="$(sed -n 's/^kubernetes_version=//p' scripts/local/up.sh)"
[[ "$kube" =~ ^1\.3[5-7]\. ]] || fail "Kubernetes $kube не підтримується обраною версією CloudNativePG"

mkdir -p .local
work="$(mktemp -d "$PWD/.local/postgres-test.XXXXXX")"
trap 'rm -rf "$work"' EXIT
cp -R "$chart" "$work/chart"
rm -rf "$work/chart/charts"
mkdir "$work/chart/charts" "$work/docs"
helm pull cloudnative-pg --repo "$repo" --version "$version" --destination "$work/chart/charts" >/dev/null
echo "$sha256  $work/chart/charts/cloudnative-pg-$version.tgz" | sha256sum --check --quiet || fail "архів чарта змінився"

out="$work/rendered.yaml"
helm template postgres "$work/chart" --namespace postgres --include-crds --kube-version "$kube" >"$out"

# Кожен документ рендеру в окремому файлі.
awk -v dir="$work/docs" '/^---/ { n++; next } { print > (dir "/" n+0) }' "$out"
docs() {
  grep -lxE "kind: ($1)" "$work"/docs/* || true
}
doc_name() {
  sed -n '/^metadata:/,/^[a-z]*:$/s/^  name: //p' "$1" | head -1 | tr -d '"'
}

mapfile -t workloads < <(docs 'Deployment|StatefulSet|DaemonSet|Job|CronJob|Pod')
((${#workloads[@]} == 1)) || fail "очікується лише оператор, є ${#workloads[@]}"
operator="${workloads[0]}"
for want in '^kind: Deployment$' '^  replicas: 1$' 'runAsNonRoot: true' 'readOnlyRootFilesystem: true' \
  'allowPrivilegeEscalation: false' 'type: RuntimeDefault' '- ALL$' '^ +requests:' '^ +limits:'; do
  grep -Eq -- "$want" "$operator" || fail "оператор: немає $want"
done
if grep -Eq 'privileged: true|hostNetwork: true|hostPath:' "$operator"; then fail "оператор: доступ до вузла"; fi
(($(grep -cE '^ +(- )?image:' "$operator") == 1)) || fail "оператор: очікується один контейнер"

# Той самий образ із digest запускає оператор і потрапляє в поди баз.
image='ghcr\.io/cloudnative-pg/cloudnative-pg:1\.31\.0@sha256:[0-9a-f]{64}'
grep -Eq "^ +(- )?image: \"?$image\"?\$" "$operator" || fail "образ оператора без закріпленої версії й digest"
grep -Eq "value: \"?$image\"?\$" < <(grep -A1 'name: OPERATOR_IMAGE_NAME$' "$operator") ||
  fail "OPERATOR_IMAGE_NAME без digest"
# Типовий образ бази теж за digest, інакше політика образів відхилить поди.
grep -Eq '^  POSTGRES_IMAGE_NAME: "?ghcr\.io/cloudnative-pg/postgresql:19\.0-standard-trixie@sha256:[0-9a-f]{64}"?$' "$out" ||
  fail "типовий образ PostgreSQL без digest"

# Оператор стежить лише за своїм простором.
grep -Eq '^  WATCH_NAMESPACE: "?postgres"?$' "$out" || fail "оператор стежить за всім кластером"
# Прив'язана ClusterRole читає nodes і каталоги образів та оновлює вебхуки, більше нічого.
mapfile -t bindings < <(docs ClusterRoleBinding)
((${#bindings[@]} == 1)) || fail "очікується один ClusterRoleBinding"
bound="$(sed -n '/^roleRef:/,/^subjects:/s/^  name: //p' "${bindings[0]}" | tr -d '"')"
role=
for doc in $(docs ClusterRole); do
  [[ "$(doc_name "$doc")" == "$bound" ]] && role="$doc"
done
[[ -n "$role" ]] || fail "немає прив'язаної ClusterRole"
resources="$(awk '/^ *(- )?resources:$/ { r = 1; next } /^ *(- )?(apiGroups|verbs|resourceNames):/ { r = 0 }
  r && /^ *- / { print $2 }' "$role" | sort | tr '\n' ' ')"
[[ "$resources" == "clusterimagecatalogs mutatingwebhookconfigurations nodes validatingwebhookconfigurations " ]] ||
  fail "зайві права на весь кластер: $resources"
if grep -Eq "^ *- [\"']?(create|update|delete|deletecollection|\*)[\"']?\$" "$role"; then fail "зайві дії на весь кластер"; fi
if grep -q 'aggregate-to-' "$out"; then fail "права додано до стандартних ролей"; fi

mapfile -t secrets < <(docs Secret)
((${#secrets[@]} == 0)) || fail "у рендері є Secret"

# CRD лишаються після видалення релізу, інакше зникнуть і бази.
mapfile -t crds < <(docs CustomResourceDefinition)
((${#crds[@]} > 0)) || fail "немає CRD"
for doc in "${crds[@]}"; do
  grep -q 'helm.sh/resource-policy: keep' "$doc" || fail "$(doc_name "$doc"): CRD не захищено від видалення"
done

mapfile -t policies < <(docs NetworkPolicy)
((${#policies[@]} == 1)) || fail "очікується 1 NetworkPolicy, є ${#policies[@]}"
grep -q 'policyTypes: \[Ingress, Egress\]' "${policies[0]}" || fail "політика не обмежує обидва напрямки"
for label in 'app.kubernetes.io/name: cloudnative-pg' 'app.kubernetes.io/instance: postgres'; do
  grep -qx "      $label" < <(grep -A3 '^  podSelector:' "${policies[0]}") || fail "політика без мітки $label"
  grep -qx "        $label" "$operator" || fail "под без мітки $label"
done

# Політика образів перевіряє оператор і відхиляє образ без digest.
policy=policies/images/public-images.yaml
kyverno apply "$policy" --resource "$operator" >"$work/allowed.log" 2>&1 ||
  fail "образ відхилено: $(cat "$work/allowed.log")"
grep -Eq 'pass: 1, fail: 0, warn: 0, error: 0, skip: 0' "$work/allowed.log" ||
  fail "політика образів не перевірила оператор: $(cat "$work/allowed.log")"
sed -E 's/@sha256:[0-9a-f]{64}//' "$operator" >"$work/tag-only.yaml"
if kyverno apply "$policy" --resource "$work/tag-only.yaml" >"$work/denied.log" 2>&1; then
  fail "образ без digest не відхилено"
fi
grep -Eq 'fail: [1-9]' "$work/denied.log" || fail "відмова не від політики: $(cat "$work/denied.log")"

echo "PASS: PostgreSQL operator"
