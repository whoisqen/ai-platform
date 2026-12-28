#!/usr/bin/env bash
# Перевіряє вхідний шлюз і сертифікати без кластера; чарти й CRD завантажуються з репозиторіїв розробників.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/../.."

fail() {
  echo "FAIL: $*" >&2
  exit 1
}

chart=platform/network/ingress
cilium=platform/network/cilium
crds=$cilium/files/gateway-api.sha256
corefile=$chart/files/coredns.yaml
for file in "$chart"/{Chart.yaml,Chart.lock,values.yaml,values-local.yaml,network-policy.yaml,README.md} \
  "$chart"/templates/{certificates.yaml,gateway.yaml,network-policy.yaml} "$corefile" "$crds" "$cilium/values-local.yaml"; do
  [[ -f "$file" ]] || fail "$file: немає файлу сервісу"
done

cm_version=v1.22.0
cm_sha256=32282a777ad6a5719960dc9792877520bfa209dd5344e27f642860f28bd19301
cilium_version=1.20.6
cilium_sha256=f7039072dc5b78e038aa6327deb37f6e74f9a0a659b9a2113e9616aab750d46a
for file in "$chart"/{Chart.yaml,Chart.lock}; do
  grep -Eq "^ *(- )?version: $cm_version\$" "$file" || fail "$file: версія чарта не $cm_version"
done
kube="$(sed -n 's/^kubernetes_version=//p' scripts/local/up.sh)"

mkdir -p .local
work="$(mktemp -d "$PWD/.local/ingress-test.XXXXXX")"
trap 'rm -rf "$work"' EXIT

# CRD Gateway API: сім стандартних, з однієї версії, вміст за sha256.
crd_version=v1.6.3
crd_base=https://raw.githubusercontent.com/kubernetes-sigs/gateway-api/$crd_version/config/crd/standard
expected="backendtlspolicies gatewayclasses gateways grpcroutes httproutes referencegrants tlsroutes "
listed="$(sed -n "s|^[0-9a-f]\{64\}  $crd_base/gateway\.networking\.k8s\.io_\([a-z]*\)\.yaml\$|\1|p" "$crds" | sort | tr '\n' ' ')"
[[ "$listed" == "$expected" && "$(wc -l <"$crds")" -eq 7 ]] || fail "$crds: перелік CRD інший: $listed"
mkdir "$work/crds"
while read -r sum url; do
  curl -fsSL "$url" -o "$work/crds/${url##*/}"
  echo "$sum  $work/crds/${url##*/}" | sha256sum --check --quiet || fail "CRD змінився: $url"
done <"$crds"

render() { # output values...
  local out=$1 args=()
  shift
  for file in "$@"; do args+=(-f "$work/chart/$file"); done
  helm template ingress "$work/chart" --namespace ingress --kube-version "$kube" "${args[@]}" >"$out"
}
cp -R "$chart" "$work/chart"
rm -rf "$work/chart/charts"
mkdir "$work/chart/charts"
helm pull cert-manager --repo https://charts.jetstack.io --version "$cm_version" --destination "$work/chart/charts" >/dev/null
echo "$cm_sha256  $work/chart/charts/cert-manager-$cm_version.tgz" | sha256sum --check --quiet || fail "архів cert-manager змінився"
local_out=$work/local.yaml
render "$local_out" values-local.yaml
render "$work/common.yaml"

split() { # file dir
  mkdir -p "$2"
  awk -v dir="$2" '/^---/ { n++; next } { print > (dir "/" n+0) }' "$1"
}
split "$local_out" "$work/docs"
docs() { grep -lxE "kind: ($1)" "$work"/docs/* || true; }
doc_name() { sed -n '/^metadata:/,/^[a-z]*:$/s/^  name: //p' "$1" | head -1 | tr -d '"'; }
count() { grep -cE -- "$1" "$2" || true; }
has() { grep -qE -- "$2" "$1" || fail "$3"; }

# Шлюз: один HTTPS-слухач на 8443, маршрути лише з позначених просторів.
mapfile -t gateways < <(docs Gateway)
((${#gateways[@]} == 1)) || fail "потрібен один Gateway"
gateway=${gateways[0]}
gateway_name="$(doc_name "$gateway")"
has "$gateway" '^  gatewayClassName: cilium$' "інший GatewayClass"
[[ "$(count '^ *port: ' "$gateway")" == 1 ]] || fail "зайві слухачі"
has "$gateway" '^      port: 8443$' "порт local не 8443"
has "$gateway" '^      protocol: HTTPS$' "не HTTPS"
has "$gateway" '^      hostname: "\*\.localhost"$' "слухач не обмежений *.localhost"
has "$gateway" '^        mode: Terminate$' "TLS не завершується на шлюзі"
has "$gateway" '^          from: Selector$' "маршрути дозволені не за міткою"
has "$gateway" 'ai-platform/gateway-access: "true"' "немає мітки дозволу"
if grep -qE '^kind: (Deployment|ClusterRole|ClusterRoleBinding|CustomResourceDefinition|NetworkPolicy)$' "$work/common.yaml"; then
  fail "cert-manager і його права поза local"
fi
if grep -q 'rbac.authorization.k8s.io/aggregate-to-' "$local_out"; then fail "права cert-manager додані до вбудованих ролей"; fi
grep -qE '^      port: 443$' "$work/common.yaml" || fail "спільний порт не 443"
if grep -qE '^kind: (Issuer|ClusterIssuer|Certificate)$' "$work/common.yaml"; then fail "самопідписаний CA поза local"; fi

# Сертифікати: власний CA в межах простору, явні назви, без wildcard під .localhost.
if [[ -n "$(docs ClusterIssuer)" ]]; then fail "Issuer має бути в межах простору"; fi
[[ "$(docs Issuer | wc -l)" == 2 && "$(docs Certificate | wc -l)" == 2 ]] || fail "потрібні два Issuer і два Certificate"
for doc in $(docs 'Issuer|Certificate|Gateway'); do
  has "$doc" 'argocd\.argoproj\.io/sync-wave:' "$(doc_name "$doc"): немає хвилі синхронізації"
  has "$doc" 'SkipDryRunOnMissingResource=true' "$(doc_name "$doc"): Argo CD не пропустить відсутній CRD"
done
leaf=
for doc in $(docs Certificate); do grep -q 'isCA: true' "$doc" || leaf=$doc; done
[[ -n "$leaf" ]] || fail "немає сертифіката шлюзу"
for host in keycloak argocd grafana; do has "$leaf" "^    - \"?$host\.localhost\"?\$" "немає SAN $host.localhost"; done
if grep -qF '*' <(sed -n '/dnsNames:/,$p' "$leaf"); then fail "wildcard SAN: OpenSSL його не приймає"; fi
secret_name="$(sed -n 's/^  secretName: //p' "$leaf")"
has "$gateway" "name: $secret_name\$" "шлюз посилається на інший секрет"
for doc in $(docs Secret); do
  if grep -Eq '^(data|stringData):' "$doc"; then fail "$(doc_name "$doc"): Secret зі значеннями в Git"; fi
done

# DNS подів: та сама назва веде на Service шлюзу, решта Corefile як у Talos.
target="cilium-gateway-$gateway_name.ingress.svc.cluster.local."
grep -qF "name regex ^(.+)\\.localhost\\.\$ $target" "$corefile" || fail "Corefile не веде *.localhost на $target"
has "$corefile" '^ +answer auto$' "відповідь не повертає запитану назву"
for line in 'kubernetes cluster.local in-addr.arpa ip6.arpa \{' 'forward \. /etc/resolv.conf \{' 'reload$' 'loop$'; do
  has "$corefile" "^ +$line" "Corefile втратив рядок Talos: $line"
done

# Поди cert-manager: закріплені образи, межі, без root.
mapfile -t workloads < <(docs 'Deployment|StatefulSet|DaemonSet|Job|CronJob')
names="$(for doc in "${workloads[@]}"; do doc_name "$doc"; done | sort | tr '\n' ' ')"
[[ "$names" == "cert-manager cert-manager-cainjector cert-manager-webhook " ]] || fail "інший склад подів: $names"
for doc in "${workloads[@]}"; do
  name="$(doc_name "$doc")"
  containers="$(count '^ *(- )?image:' "$doc")"
  pinned="$(count '^ *(- )?image: "?quay\.io/jetstack/cert-manager-[a-z]+(:v1\.22\.0)?@sha256:[0-9a-f]{64}"?$' "$doc")"
  ((containers > 0 && pinned == containers)) || fail "$name: образ без digest"
  for want in '^ *limits:' '^ *requests:' 'readOnlyRootFilesystem: true' 'allowPrivilegeEscalation: false' '- ALL$'; do
    have="$(count "$want" "$doc")"
    ((have == containers)) || fail "$name: '$want' $have із $containers контейнерів"
  done
  has "$doc" 'runAsNonRoot: true' "$name: запуск від root"
  has "$doc" 'type: RuntimeDefault' "$name: немає seccomp"
  if grep -Eq 'privileged: true|hostNetwork: true|hostPath:' "$doc"; then fail "$name: доступ до вузла"; fi
done
has "$local_out" 'acme-http01-solver-image=quay\.io/jetstack/cert-manager-acmesolver(:v1\.22\.0)?@sha256:' "образ acmesolver без digest"

mapfile -t policies < <(docs NetworkPolicy)
((${#policies[@]} == ${#workloads[@]})) || fail "NetworkPolicy ${#policies[@]}, подів ${#workloads[@]}"
for doc in "${policies[@]}"; do
  has "$doc" 'policyTypes: \[Ingress, Egress\]' "політика не обмежує обидва напрямки"
done
for doc in "${workloads[@]}"; do
  label="$(sed -n '/^  template:/,/^    spec:/s/^        app\.kubernetes\.io\/name: //p' "$doc" | tr -d '"')"
  matched=0
  for policy_doc in "${policies[@]}"; do
    if grep -qE "^      app\.kubernetes\.io/name: $label\$" "$policy_doc"; then matched=$((matched + 1)); fi
  done
  ((matched == 1)) || fail "$label: політик $matched замість однієї"
done

policy=policies/images/public-images.yaml
for doc in "${workloads[@]}"; do
  echo ---
  cat "$doc"
done >"$work/workloads.yaml"
kyverno apply "$policy" --resource "$work/workloads.yaml" >"$work/allowed.log" 2>&1 ||
  fail "образи відхилено: $(cat "$work/allowed.log")"
grep -Eq "pass: ${#workloads[@]}, fail: 0, warn: 0, error: 0, skip: 0" "$work/allowed.log" ||
  fail "політика образів не перевірила всі поди: $(cat "$work/allowed.log")"
sed -E 's/@sha256:[0-9a-f]{64}/:v1.22.0/' "$work/workloads.yaml" >"$work/tag-only.yaml"
if kyverno apply "$policy" --resource "$work/tag-only.yaml" >"$work/denied.log" 2>&1; then
  fail "образ без digest не відхилено"
fi
grep -Eq 'fail: [1-9]' "$work/denied.log" || fail "відмова не від політики: $(cat "$work/denied.log")"

# Cilium: Gateway API увімкнено всюди, слухач на мережі вузла лише в local.
cp -R "$cilium" "$work/cilium"
rm -rf "$work/cilium/charts"
mkdir "$work/cilium/charts"
helm pull cilium --repo https://helm.cilium.io/ --version "$cilium_version" --destination "$work/cilium/charts" >/dev/null
echo "$cilium_sha256  $work/cilium/charts/cilium-$cilium_version.tgz" | sha256sum --check --quiet || fail "архів Cilium змінився"
render_cilium() {
  helm template cilium "$work/cilium" --namespace kube-system --kube-version "$kube" \
    --api-versions gateway.networking.k8s.io/v1/GatewayClass "$@"
}
render_cilium -f "$work/cilium/values-local.yaml" >"$work/cilium-local.yaml"
render_cilium >"$work/cilium-common.yaml"
for out in "$work"/cilium-{local,common}.yaml; do
  has "$out" '^  enable-gateway-api: "true"$' "Gateway API вимкнено"
  has "$out" '^kind: GatewayClass$' "немає GatewayClass"
done
has "$work/cilium-local.yaml" '^  gateway-api-hostnetwork-enabled: "true"$' "local без слухача на мережі вузла"
has "$work/cilium-common.yaml" '^  gateway-api-hostnetwork-enabled: "false"$' "мережа вузла поза local"
has "$work/cilium-local.yaml" '^  gateway-api-hostnetwork-nodelabelselector: ""$' "слухач обмежений вузлами"
if grep -q 'NET_BIND_SERVICE' "$work/cilium-local.yaml"; then fail "зайва capability для порту понад 1023"; fi

echo "PASS: ingress"
