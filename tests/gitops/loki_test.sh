#!/usr/bin/env bash
# Перевіряє чарт Loki без кластера; архів чарта завантажується з репозиторію grafana-community.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/../.."

fail() {
  echo "FAIL: $*" >&2
  exit 1
}

chart=platform/monitoring/loki
for file in "$chart"/{Chart.yaml,Chart.lock,values.yaml,network-policy.yaml,README.md,templates/network-policy.yaml}; do
  [[ -f "$file" ]] || fail "$file: немає файлу сервісу"
done

version=22.8.1
sha256=ec84f5213fafc61103061a5c214e8b25d04faae8a3efae826234fd80088da26f
repo=https://grafana-community.github.io/helm-charts
for file in Chart.yaml Chart.lock; do
  grep -Eq "^ *(- )?version: $version\$" "$chart/$file" || fail "$file: версія чарта не $version"
done

kube="$(sed -n 's/^kubernetes_version=//p' scripts/local/up.sh)"
[[ -n "$kube" ]] || fail "немає версії Kubernetes у scripts/local/up.sh"

mkdir -p .local
work="$(mktemp -d "$PWD/.local/loki-test.XXXXXX")"
trap 'rm -rf "$work"' EXIT
cp -R "$chart" "$work/chart"
rm -rf "$work/chart/charts"
mkdir "$work/chart/charts" "$work/docs"
helm pull loki --repo "$repo" --version "$version" --destination "$work/chart/charts" >/dev/null
echo "$sha256  $work/chart/charts/loki-$version.tgz" | sha256sum --check --quiet || fail "архів чарта змінився"

out="$work/rendered.yaml"
helm template loki "$work/chart" --namespace monitoring --include-crds --kube-version "$kube" >"$out"

# Кожен документ рендеру в окремому файлі.
awk -v dir="$work/docs" '/^---/ { n++; next } { print > (dir "/" n+0) }' "$out"
docs() {
  grep -lxE "kind: ($1)" "$work"/docs/* || true
}

# Лише ці види: без Secret, RBAC, Job, DaemonSet і зайвих компонентів.
kinds="$(sed -n 's/^kind: //p' "$out" | sort | tr '\n' ' ')"
[[ "$kinds" == "ConfigMap ConfigMap NetworkPolicy Service Service Service ServiceAccount StatefulSet " ]] ||
  fail "неочікувані ресурси: $kinds"

workload="$(docs StatefulSet)"
for want in '^  replicas: 1$' 'runAsNonRoot: true' 'readOnlyRootFilesystem: true' \
  'allowPrivilegeEscalation: false' 'type: RuntimeDefault' '- ALL$' '^ +requests:' '^ +limits:' \
  'enableServiceLinks: false' 'automountServiceAccountToken: false' 'storage: "?5Gi"?$'; do
  grep -Eq -- "$want" "$workload" || fail "Loki: немає $want"
done
if grep -Eq 'privileged: true|hostNetwork: true|hostPath:' "$workload"; then fail "Loki: доступ до вузла"; fi
(($(grep -cE '^ +(- )?image:' "$workload") == 1)) || fail "Loki: очікується один контейнер"
grep -Eq '^ +(- )?image: "?docker\.io/grafana/loki:3\.7\.11@sha256:[0-9a-f]{64}"?$' "$workload" ||
  fail "образ Loki без закріпленої версії й digest"
grep -q 'automountServiceAccountToken: false' "$(docs ServiceAccount)" || fail "обліковий запис монтує токен"

# Конфігурація Loki з ConfigMap, без відступу маніфесту.
config="$work/config.yaml"
awk '/^  config\.yaml: \|/ { c = 1; next } c && /^[^ ]|^  [^ ]/ { c = 0 } c { sub(/^    /, ""); print }' "$out" >"$config"
[[ -s "$config" ]] || fail "немає config.yaml"
# section <назва>: рядки одного блоку верхнього рівня.
section() {
  awk -v name="$1:" '$0 == name { s = 1; next } /^[^ ]/ { s = 0 } s' "$config"
}
expect() {
  grep -Eqx -- "  $2" < <(section "$1") || fail "config.yaml: у $1 немає $2"
}
# Власний журнал Loki на рівні info містить тексти запитів LogQL.
expect server 'log_level: warn'
# Без телеметрії назовні.
expect analytics 'reporting_enabled: false'
# Строк зберігання діє лише разом із compactor.
expect limits_config 'retention_period: 72h'
expect compactor 'retention_enabled: true'
expect compactor 'delete_request_store: filesystem'
expect common 'replication_factor: 1'
grep -q 'object_store: filesystem' "$config" || fail "config.yaml: сховище не filesystem"
grep -q 'schema: v13' "$config" || fail "config.yaml: схема не v13"
if grep -Eq 's3:|memcached|alertmanager_url' "$config"; then fail "config.yaml: зовнішнє сховище, кеш чи сповіщення"; fi

policy_doc="$(docs NetworkPolicy)"
grep -q 'policyTypes: \[Ingress, Egress\]' "$policy_doc" || fail "політика не обмежує обидва напрямки"
for label in 'app.kubernetes.io/name: loki' 'app.kubernetes.io/instance: loki'; do
  grep -qx "      $label" < <(grep -A3 '^  podSelector:' "$policy_doc") || fail "політика без мітки $label"
  grep -qx "        $label" "$workload" || fail "под без мітки $label"
done
# Порти API-сервера, HTTPS і порти без адресата не відкриваються.
if grep -Eq 'port: (443|6443|80)\b|ipBlock|^ +- ports:' "$policy_doc"; then fail "зайвий напрямок у політиці"; fi

# Політика образів пропускає под і відхиляє образ без digest.
policy=policies/images/public-images.yaml
kyverno apply "$policy" --resource "$workload" >"$work/allowed.log" 2>&1 ||
  fail "образ відхилено: $(cat "$work/allowed.log")"
grep -Eq 'pass: 1, fail: 0, warn: 0, error: 0, skip: 0' "$work/allowed.log" ||
  fail "політика образів не перевірила Loki: $(cat "$work/allowed.log")"
sed -E 's/@sha256:[0-9a-f]{64}//' "$workload" >"$work/tag-only.yaml"
if kyverno apply "$policy" --resource "$work/tag-only.yaml" >"$work/denied.log" 2>&1; then
  fail "образ без digest не відхилено"
fi
grep -Eq 'fail: [1-9]' "$work/denied.log" || fail "відмова не від політики: $(cat "$work/denied.log")"

echo "PASS: Loki"
