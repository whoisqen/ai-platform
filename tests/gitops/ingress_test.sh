#!/usr/bin/env bash
# Checks the ingress gateway and certificates without a cluster; charts and CRDs are downloaded from upstream.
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
  [[ -f "$file" ]] || fail "$file: service file is missing"
done

cm_version=v1.22.0
cm_sha256=32282a777ad6a5719960dc9792877520bfa209dd5344e27f642860f28bd19301
cilium_version=1.20.6
cilium_sha256=f7039072dc5b78e038aa6327deb37f6e74f9a0a659b9a2113e9616aab750d46a
for file in "$chart"/{Chart.yaml,Chart.lock}; do
  grep -Eq "^ *(- )?version: $cm_version\$" "$file" || fail "$file: chart version is not $cm_version"
done
kube="$(sed -n 's/^kubernetes_version=//p' scripts/local/up.sh)"

mkdir -p .local
work="$(mktemp -d "$PWD/.local/ingress-test.XXXXXX")"
trap 'rm -rf "$work"' EXIT

# Gateway API CRDs: seven standard ones, one version, content pinned by sha256.
crd_version=v1.6.3
crd_base=https://raw.githubusercontent.com/kubernetes-sigs/gateway-api/$crd_version/config/crd/standard
expected="backendtlspolicies gatewayclasses gateways grpcroutes httproutes referencegrants tlsroutes "
listed="$(sed -n "s|^[0-9a-f]\{64\}  $crd_base/gateway\.networking\.k8s\.io_\([a-z]*\)\.yaml\$|\1|p" "$crds" | sort | tr '\n' ' ')"
[[ "$listed" == "$expected" && "$(wc -l <"$crds")" -eq 7 ]] || fail "$crds: unexpected CRD list: $listed"
mkdir "$work/crds"
while read -r sum url; do
  curl -fsSL "$url" -o "$work/crds/${url##*/}"
  echo "$sum  $work/crds/${url##*/}" | sha256sum --check --quiet || fail "the CRD changed: $url"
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
echo "$cm_sha256  $work/chart/charts/cert-manager-$cm_version.tgz" | sha256sum --check --quiet || fail "the cert-manager archive changed"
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

# Gateway: one HTTPS listener on 8443, routes only from labelled namespaces.
mapfile -t gateways < <(docs Gateway)
((${#gateways[@]} == 1)) || fail "expected one Gateway"
gateway=${gateways[0]}
gateway_name="$(doc_name "$gateway")"
has "$gateway" '^  gatewayClassName: cilium$' "unexpected GatewayClass"
[[ "$(count '^ *port: ' "$gateway")" == 1 ]] || fail "extra listeners"
has "$gateway" '^      port: 8443$' "the local port is not 8443"
has "$gateway" '^      protocol: HTTPS$' "not HTTPS"
has "$gateway" '^      hostname: "\*\.localhost"$' "the listener is not restricted to *.localhost"
has "$gateway" '^        mode: Terminate$' "TLS does not terminate at the gateway"
has "$gateway" '^          from: Selector$' "routes are not allowed by label"
has "$gateway" 'ai-platform/gateway-access: "true"' "the access label is missing"
if grep -qE '^kind: (Deployment|ClusterRole|ClusterRoleBinding|CustomResourceDefinition|NetworkPolicy)$' "$work/common.yaml"; then
  fail "cert-manager and its permissions outside local"
fi
if grep -q 'rbac.authorization.k8s.io/aggregate-to-' "$local_out"; then fail "cert-manager permissions are added to built-in roles"; fi
grep -qE '^      port: 443$' "$work/common.yaml" || fail "the common port is not 443"
if grep -qE '^kind: (Issuer|ClusterIssuer|Certificate)$' "$work/common.yaml"; then fail "self-signed CA outside local"; fi

# Certificates: namespaced own CA, explicit names, no wildcard under .localhost.
if [[ -n "$(docs ClusterIssuer)" ]]; then fail "the Issuer must be namespaced"; fi
[[ "$(docs Issuer | wc -l)" == 2 && "$(docs Certificate | wc -l)" == 2 ]] || fail "expected two Issuers and two Certificates"
for doc in $(docs 'Issuer|Certificate|Gateway'); do
  has "$doc" 'argocd\.argoproj\.io/sync-wave:' "$(doc_name "$doc"): no sync wave"
  has "$doc" 'SkipDryRunOnMissingResource=true' "$(doc_name "$doc"): Argo CD will not skip a missing CRD"
done
leaf=
for doc in $(docs Certificate); do grep -q 'isCA: true' "$doc" || leaf=$doc; done
[[ -n "$leaf" ]] || fail "no gateway certificate"
for host in keycloak argocd grafana; do has "$leaf" "^    - \"?$host\.localhost\"?\$" "SAN $host.localhost is missing"; done
if grep -qF '*' <(sed -n '/dnsNames:/,$p' "$leaf"); then fail "wildcard SAN: OpenSSL rejects it"; fi
secret_name="$(sed -n 's/^  secretName: //p' "$leaf")"
has "$gateway" "name: $secret_name\$" "the gateway references another secret"
for doc in $(docs Secret); do
  if grep -Eq '^(data|stringData):' "$doc"; then fail "$(doc_name "$doc"): Secret with values in Git"; fi
done

# Pod DNS: the same name resolves to the gateway Service, the rest of the Corefile is as in Talos.
target="cilium-gateway-$gateway_name.ingress.svc.cluster.local."
grep -qF "name regex ^(.+)\\.localhost\\.\$ $target" "$corefile" || fail "Corefile does not point *.localhost to $target"
has "$corefile" '^ +answer auto$' "the answer does not keep the queried name"
for line in 'kubernetes cluster.local in-addr.arpa ip6.arpa \{' 'forward \. /etc/resolv.conf \{' 'reload$' 'loop$'; do
  has "$corefile" "^ +$line" "Corefile lost a Talos line: $line"
done

# cert-manager pods: pinned images, limits, no root.
mapfile -t workloads < <(docs 'Deployment|StatefulSet|DaemonSet|Job|CronJob')
names="$(for doc in "${workloads[@]}"; do doc_name "$doc"; done | sort | tr '\n' ' ')"
[[ "$names" == "cert-manager cert-manager-cainjector cert-manager-webhook " ]] || fail "unexpected pods: $names"
for doc in "${workloads[@]}"; do
  name="$(doc_name "$doc")"
  containers="$(count '^ *(- )?image:' "$doc")"
  pinned="$(count '^ *(- )?image: "?quay\.io/jetstack/cert-manager-[a-z]+(:v1\.22\.0)?@sha256:[0-9a-f]{64}"?$' "$doc")"
  ((containers > 0 && pinned == containers)) || fail "$name: image without digest"
  for want in '^ *limits:' '^ *requests:' 'readOnlyRootFilesystem: true' 'allowPrivilegeEscalation: false' '- ALL$'; do
    have="$(count "$want" "$doc")"
    ((have == containers)) || fail "$name: '$want' in $have of $containers containers"
  done
  has "$doc" 'runAsNonRoot: true' "$name: runs as root"
  has "$doc" 'type: RuntimeDefault' "$name: no seccomp"
  if grep -Eq 'privileged: true|hostNetwork: true|hostPath:' "$doc"; then fail "$name: node access"; fi
done
has "$local_out" 'acme-http01-solver-image=quay\.io/jetstack/cert-manager-acmesolver(:v1\.22\.0)?@sha256:' "acmesolver image without digest"

mapfile -t policies < <(docs NetworkPolicy)
((${#policies[@]} == ${#workloads[@]})) || fail "NetworkPolicy ${#policies[@]}, pods ${#workloads[@]}"
for doc in "${policies[@]}"; do
  has "$doc" 'policyTypes: \[Ingress, Egress\]' "the policy does not restrict both directions"
done
for doc in "${workloads[@]}"; do
  label="$(sed -n '/^  template:/,/^    spec:/s/^        app\.kubernetes\.io\/name: //p' "$doc" | tr -d '"')"
  matched=0
  for policy_doc in "${policies[@]}"; do
    if grep -qE "^      app\.kubernetes\.io/name: $label\$" "$policy_doc"; then matched=$((matched + 1)); fi
  done
  ((matched == 1)) || fail "$label: $matched policies instead of one"
done

policy=policies/images/public-images.yaml
for doc in "${workloads[@]}"; do
  echo ---
  cat "$doc"
done >"$work/workloads.yaml"
kyverno apply "$policy" --resource "$work/workloads.yaml" >"$work/allowed.log" 2>&1 ||
  fail "images rejected: $(cat "$work/allowed.log")"
grep -Eq "pass: ${#workloads[@]}, fail: 0, warn: 0, error: 0, skip: 0" "$work/allowed.log" ||
  fail "the image policy did not check every pod: $(cat "$work/allowed.log")"
sed -E 's/(:v1\.22\.0)?@sha256:[0-9a-f]{64}/:v1.22.0/' "$work/workloads.yaml" >"$work/tag-only.yaml"
if kyverno apply "$policy" --resource "$work/tag-only.yaml" >"$work/denied.log" 2>&1; then
  fail "an image without digest was not rejected"
fi
grep -Eq 'fail: [1-9]' "$work/denied.log" || fail "rejected by something other than the policy: $(cat "$work/denied.log")"

# Cilium: Gateway API on everywhere, host network listener only in local.
cp -R "$cilium" "$work/cilium"
rm -rf "$work/cilium/charts"
mkdir "$work/cilium/charts"
helm pull cilium --repo https://helm.cilium.io/ --version "$cilium_version" --destination "$work/cilium/charts" >/dev/null
echo "$cilium_sha256  $work/cilium/charts/cilium-$cilium_version.tgz" | sha256sum --check --quiet || fail "the Cilium archive changed"
render_cilium() {
  helm template cilium "$work/cilium" --namespace kube-system --kube-version "$kube" \
    --api-versions gateway.networking.k8s.io/v1/GatewayClass "$@"
}
render_cilium -f "$work/cilium/values-local.yaml" >"$work/cilium-local.yaml"
render_cilium >"$work/cilium-common.yaml"
for out in "$work"/cilium-{local,common}.yaml; do
  has "$out" '^  enable-gateway-api: "true"$' "Gateway API is disabled"
  has "$out" '^kind: GatewayClass$' "no GatewayClass"
done
has "$work/cilium-local.yaml" '^  gateway-api-hostnetwork-enabled: "true"$' "local has no host network listener"
has "$work/cilium-common.yaml" '^  gateway-api-hostnetwork-enabled: "false"$' "host network outside local"
has "$work/cilium-local.yaml" '^  gateway-api-hostnetwork-nodelabelselector: ""$' "the listener is restricted to some nodes"
if grep -q 'NET_BIND_SERVICE' "$work/cilium-local.yaml"; then fail "unneeded capability for a port above 1023"; fi

echo "PASS: ingress"
