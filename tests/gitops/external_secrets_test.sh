#!/usr/bin/env bash
# Перевіряє чарт External Secrets і Reloader без кластера; архіви чартів завантажуються з репозиторіїв.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/../.."

fail() {
  echo "FAIL: $*" >&2
  exit 1
}

chart=platform/security/external-secrets
for file in "$chart"/{Chart.yaml,Chart.lock,values.yaml,network-policy.yaml,README.md} \
  "$chart"/templates/{network-policy,rbac,refresh-policy}.yaml; do
  [[ -f "$file" ]] || fail "$file: немає файлу сервісу"
done

eso_version=3.0.0
eso_sha256=94fd12937d82a2c26b809b1bf4b1d1425f89ee10d9e9ff420d45891f3cbed56a
eso_url=https://github.com/external-secrets/external-secrets/releases/download/helm-chart-$eso_version/external-secrets-$eso_version.tgz
reloader_version=2.2.21
reloader_sha256=b2582810fd6b0e663d6a15097cde8f4e2c9208da759f1a09352ed077284489e4
reloader_url=https://stakater.github.io/stakater-charts/reloader-$reloader_version.tgz
for file in Chart.yaml Chart.lock; do
  for version in "$eso_version" "$reloader_version"; do
    grep -Eq "^ *(- )?version: $version\$" "$chart/$file" || fail "$file: немає версії чарта $version"
  done
done

# External Secrets 3.0 і VAP перевірені для Kubernetes 1.37.
kube="$(sed -n 's/^kubernetes_version=//p' scripts/local/up.sh)"
[[ "$kube" =~ ^1\.37\. ]] || fail "Kubernetes $kube не підтримується обраною версією External Secrets"

mkdir -p .local
work="$(mktemp -d "$PWD/.local/external-secrets-test.XXXXXX")"
trap 'rm -rf "$work"' EXIT
cp -R "$chart" "$work/chart"
rm -rf "$work/chart/charts"
mkdir "$work/chart/charts" "$work/docs"
curl -sSfL --retry 3 -o "$work/chart/charts/external-secrets-$eso_version.tgz" "$eso_url"
curl -sSfL --retry 3 -o "$work/chart/charts/reloader-$reloader_version.tgz" "$reloader_url"
sha256sum --check --quiet <<EOF || fail "архів чарта змінився"
$eso_sha256  $work/chart/charts/external-secrets-$eso_version.tgz
$reloader_sha256  $work/chart/charts/reloader-$reloader_version.tgz
EOF

out="$work/rendered.yaml"
helm template external-secrets "$work/chart" --namespace external-secrets --include-crds --kube-version "$kube" >"$out"

# Кожен документ рендеру в окремому файлі.
awk -v dir="$work/docs" '/^---/ { n++; next } { print > (dir "/" n+0) }' "$out"
docs() {
  grep -lxE "kind: ($1)" "$work"/docs/* || true
}
doc_name() {
  sed -n '/^metadata:/,/^[a-z]*:$/s/^  name: //p' "$1" | head -1 | tr -d '"'
}
doc_namespace() {
  sed -n '/^metadata:/,/^[a-z]*:$/s/^  namespace: //p' "$1" | head -1 | tr -d '"'
}

mapfile -t workloads < <(docs 'Deployment|StatefulSet|DaemonSet|Job|CronJob|Pod')
((${#workloads[@]} == 2)) || fail "очікується контролер і Reloader, є ${#workloads[@]}"
eso=
reloader=
for doc in "${workloads[@]}"; do
  case "$(doc_name "$doc")" in
    external-secrets) eso="$doc" ;;
    reloader) reloader="$doc" ;;
  esac
done
[[ -n "$eso" && -n "$reloader" ]] || fail "немає Deployment external-secrets або reloader"
for doc in "$eso" "$reloader"; do
  name="$(doc_name "$doc")"
  for want in '^kind: Deployment$' '^  replicas: 1$' 'runAsNonRoot: true' 'readOnlyRootFilesystem: true' \
    'allowPrivilegeEscalation: false' 'type: RuntimeDefault' '- ALL$' '^ +requests:' '^ +limits:'; do
    grep -Eq -- "$want" "$doc" || fail "$name: немає $want"
  done
  if grep -Eq 'privileged: true|hostNetwork: true|hostPath:' "$doc"; then fail "$name: доступ до вузла"; fi
  (($(grep -cE '^ +(- )?image:' "$doc") == 1)) || fail "$name: очікується один контейнер"
done
grep -Eq '^ +(- )?image: "?ghcr\.io/external-secrets/external-secrets:v3\.0\.0@sha256:[0-9a-f]{64}"?$' "$eso" ||
  fail "образ External Secrets без версії й digest"
grep -Eq '^ +(- )?image: "?ghcr\.io/stakater/reloader:v1\.4\.25@sha256:[0-9a-f]{64}"?$' "$reloader" ||
  fail "образ Reloader без версії й digest"
grep -Eq 'enableServiceLinks: false' "$eso" || fail "external-secrets: увімкнені service links"

# Обидва стежать лише за визначеними просторами.
grep -Eq -- '- --namespace=postgres$' "$eso" || fail "External Secrets стежить за всім кластером"
grep -Eq -- '--enable-cluster-store-reconciler=false' "$eso" || fail "увімкнено ClusterSecretStore"
grep -Eq -- '--namespaces=(external-secrets,postgres|postgres,external-secrets)"?$' "$reloader" ||
  fail "Reloader стежить не за тими просторами"
for arg in '--auto-reload-all=true' '--reload-strategy=annotations' '--resources-to-ignore=configmaps' \
  '--ignored-workload-types=jobs,cronjobs'; do
  grep -qF -- "$arg" "$reloader" || fail "Reloader без $arg"
done

# Права: лише Role у визначених просторах, нічого на весь кластер.
mapfile -t cluster < <(docs 'ClusterRole|ClusterRoleBinding')
((${#cluster[@]} == 0)) || fail "є права на весь кластер: $(for d in "${cluster[@]}"; do doc_name "$d"; done | tr '\n' ' ')"
mapfile -t roles < <(docs Role)
((${#roles[@]} > 0)) || fail "немає Role"
for doc in "${roles[@]}"; do
  [[ "$(doc_namespace "$doc")" =~ ^(external-secrets|postgres)$ ]] || fail "$(doc_name "$doc"): Role в чужому просторі"
done
if grep -Eq "^ *- [\"']?\*[\"']?\$|(resources|verbs): .*\*" "${roles[@]}"; then fail "Role з довільними правами"; fi
if grep -Eq "^ *- [\"']?(jobs|cronjobs|pods|pods/exec|roles|rolebindings)[\"']?\$" "${roles[@]}"; then
  fail "Role дає керування подами або правами"
fi
if grep -q 'aggregate-to-' "$out"; then fail "права додано до стандартних ролей"; fi
token_roles=0
for doc in "${roles[@]}"; do
  if grep -q 'serviceaccounts/token' "$doc"; then
    token_roles=$((token_roles + 1))
    grep -q 'resourceNames: \[external-secrets-openbao\]' "$doc" || fail "токени будь-якого ServiceAccount"
  fi
done
((token_roles == 1)) || fail "очікується одна Role з токеном для OpenBao, є $token_roles"

mapfile -t secrets < <(docs 'Secret|ValidatingWebhookConfiguration')
((${#secrets[@]} == 0)) || fail "у рендері є Secret або вебхук"
if grep -Eq '^ +strategy: Webhook$' "$out"; then fail "CRD потребує conversion webhook"; fi

# CRD лишаються після видалення релізу, інакше зникнуть ExternalSecret і створені ними Secret.
mapfile -t crds < <(docs CustomResourceDefinition)
((${#crds[@]} > 0)) || fail "немає CRD"
for doc in "${crds[@]}"; do
  grep -q 'helm.sh/resource-policy: keep' "$doc" || fail "$(doc_name "$doc"): CRD не захищено від видалення"
done

mapfile -t policies < <(docs NetworkPolicy)
((${#policies[@]} == 2)) || fail "очікується 2 NetworkPolicy, є ${#policies[@]}"
for doc in "${policies[@]}"; do
  grep -q 'policyTypes: \[Ingress, Egress\]' "$doc" || fail "політика не обмежує обидва напрямки"
done
for label in 'app.kubernetes.io/name: external-secrets' 'app: reloader'; do
  matched=0
  for doc in "${policies[@]}"; do
    grep -qx "      $label" < <(grep -A3 '^  podSelector:' "$doc") && matched=$((matched + 1))
  done
  ((matched == 1)) || fail "$label: політик $matched замість однієї"
  grep -qx "        $label" "${workloads[@]}" || fail "немає пода з міткою $label"
done

# Політика образів перевіряє обидва Deployment і відхиляє образ без digest.
policy=policies/images/public-images.yaml
for doc in "${workloads[@]}"; do
  echo ---
  cat "$doc"
done >"$work/deployments.yaml"
kyverno apply "$policy" --resource "$work/deployments.yaml" >"$work/allowed.log" 2>&1 ||
  fail "образи відхилено: $(cat "$work/allowed.log")"
grep -Eq 'pass: 2, fail: 0, warn: 0, error: 0, skip: 0' "$work/allowed.log" ||
  fail "політика образів не перевірила всі образи: $(cat "$work/allowed.log")"
sed -E 's/@sha256:[0-9a-f]{64}//' "$work/deployments.yaml" >"$work/tag-only.yaml"
if kyverno apply "$policy" --resource "$work/tag-only.yaml" >"$work/denied.log" 2>&1; then
  fail "образ без digest не відхилено"
fi
grep -Eq 'fail: [1-9]' "$work/denied.log" || fail "відмова не від політики: $(cat "$work/denied.log")"

# Нове значення за 5 хвилин: політика оновлення пропускає приклад з README і відхиляє повільне оновлення.
admission=()
for doc in $(docs 'ValidatingAdmissionPolicy|ValidatingAdmissionPolicyBinding'); do
  admission+=("$doc")
done
((${#admission[@]} == 2)) || fail "немає ValidatingAdmissionPolicy з прив'язкою"
for doc in "${admission[@]}"; do
  echo ---
  cat "$doc"
done >"$work/refresh-policy.yaml"
awk '/^```yaml$/ { y = 1; next } /^```$/ { y = 0 } y' "$chart/README.md" >"$work/example.yaml"
grep -qx 'kind: ExternalSecret' "$work/example.yaml" || fail "README без прикладу ExternalSecret"
grep -Eq '^  refreshInterval: 1m$' "$work/example.yaml" || fail "приклад без refreshInterval: 1m"
awk '/^---$/ { keep = 0 } /^kind: ExternalSecret$/ { keep = 1; print "apiVersion: external-secrets.io/v1" } keep' \
  "$work/example.yaml" >"$work/es.yaml"

# Kyverno дізнається тип ExternalSecret із CRD у рендері.
crd="$(grep -lx '  name: externalsecrets.external-secrets.io' "$work"/docs/*)" || fail "немає CRD ExternalSecret"
cp "$crd" "$work/crd.yaml"
admit() {
  kyverno apply "$work/refresh-policy.yaml" --resource "$1" --crd-paths "$work/crd.yaml" >"$work/admit.log" 2>&1
}
admit "$work/es.yaml" || fail "приклад відхилено: $(cat "$work/admit.log")"
grep -Eq 'pass: 1, fail: 0, warn: 0, error: 0' "$work/admit.log" ||
  fail "приклад не перевірено: $(cat "$work/admit.log")"
for change in 'refreshInterval: 2m|pass' 'refreshInterval: 3m|fail' 'refreshInterval: 1h0m0s|fail' \
  'refreshInterval: "0"|fail' $'refreshInterval: 1m\\\n  refreshPolicy: CreatedOnce|fail'; do
  sed "s/^  refreshInterval: .*/  ${change%|*}/" "$work/es.yaml" >"$work/changed.yaml"
  if admit "$work/changed.yaml"; then got=pass; else got=fail; fi
  [[ "$got" == "${change##*|}" ]] || fail "${change%|*}: очікується ${change##*|}: $(cat "$work/admit.log")"
  grep -Eq "$got: 1" "$work/admit.log" || fail "${change%|*}: не перевірено: $(cat "$work/admit.log")"
done

echo "PASS: External Secrets і Reloader"
