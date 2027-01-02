#!/usr/bin/env bash
# Checks the Keycloak chart without a cluster: render, namespaces, hardening, network and admission policies.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/../.."

fail() {
  echo "FAIL: $*" >&2
  exit 1
}

chart=platform/security/keycloak
for file in "$chart"/{Chart.yaml,values.yaml,values-local.yaml,values-local-lite.yaml,values-ci.yaml,values-prod.yaml,network-policy.yaml,README.md} \
  "$chart"/templates/{deployment,service,database,network-policy}.yaml; do
  [[ -f "$file" ]] || fail "$file: missing chart file"
done

mkdir -p .local
work="$(mktemp -d "$PWD/.local/keycloak-test.XXXXXX")"
trap 'rm -rf "$work"' EXIT
mkdir "$work/docs"
out="$work/rendered.yaml"
helm template keycloak "$chart" --namespace keycloak -f "$chart/values-local.yaml" >"$out"

# The shared values have no address, so a profile must set one.
if helm template keycloak "$chart" --namespace keycloak >/dev/null 2>&1; then fail "renders without a hostname"; fi

awk -v dir="$work/docs" '/^---/ { n++; next } { print > (dir "/" n+0) }' "$out"
docs() {
  grep -lx "kind: $1" "$work"/docs/* || true
}

mapfile -t deployments < <(docs Deployment)
((${#deployments[@]} == 1)) || fail "expected one Deployment"
deployment="${deployments[0]}"
for want in '^  replicas: 1$' 'type: Recreate' 'automountServiceAccountToken: false' 'enableServiceLinks: false' \
  'runAsNonRoot: true' 'type: RuntimeDefault' 'startupProbe:' 'readinessProbe:' 'livenessProbe:'; do
  grep -Eq -- "$want" "$deployment" || fail "Deployment: no $want"
done
# Both containers (the copy step and the server) are hardened and pinned.
for want in 'readOnlyRootFilesystem: true' 'allowPrivilegeEscalation: false' 'drop: \[ALL\]' 'limits:' \
  'image: "quay\.io/keycloak/keycloak:26\.8\.4@sha256:[0-9a-f]{64}"'; do
  (($(grep -Ec -- "$want" "$deployment") == 2)) || fail "Deployment: expected twice: $want"
done
for name in KC_DB_USERNAME KC_DB_PASSWORD KC_BOOTSTRAP_ADMIN_USERNAME KC_BOOTSTRAP_ADMIN_PASSWORD; do
  grep -q 'secretKeyRef:' < <(grep -A2 -x " *- name: $name" "$deployment") || fail "$name is not taken from a Secret"
done
[[ -z "$(docs Secret)" ]] || fail "the chart creates a Secret"

# The CloudNativePG operator watches the postgres namespace only.
mapfile -t clusters < <(docs Cluster)
((${#clusters[@]} == 1)) || fail "expected one PostgreSQL Cluster"
for want in '^  namespace: postgres$' '^  instances: 1$' '^      secret:$' '^        name: keycloak-db$' \
  'imageName: "ghcr\.io/cloudnative-pg/postgresql:18\.[0-9]+-standard-trixie@sha256:[0-9a-f]{64}"' 'limits:'; do
  grep -Eq -- "$want" "${clusters[0]}" || fail "Cluster: no $want"
done

mapfile -t policies < <(docs NetworkPolicy)
((${#policies[@]} == 2)) || fail "expected 2 NetworkPolicy, got ${#policies[@]}"
for doc in "${policies[@]}"; do
  grep -q 'policyTypes: \[Ingress, Egress\]' "$doc" || fail "a policy does not restrict both directions"
done
grep -lx '  namespace: postgres' "${policies[@]}" >/dev/null || fail "no policy for the database pods"

# Admission policies of the repository accept the pod and reject a tag without a digest.
cp "$deployment" "$work/deployment.yaml"
for policy in policies/images/public-images.yaml policies/pods/*.yaml policies/secrets/secrets-in-env.yaml; do
  kyverno apply "$policy" --resource "$work/deployment.yaml" >"$work/kyverno.log" 2>&1 ||
    fail "$policy rejects Keycloak: $(cat "$work/kyverno.log")"
  grep -Eq 'pass: [1-9][0-9]*, fail: 0, warn: 0, error: 0' "$work/kyverno.log" ||
    fail "$policy did not check Keycloak: $(cat "$work/kyverno.log")"
done
sed -E 's/@sha256:[0-9a-f]{64}//' "$work/deployment.yaml" >"$work/tag-only.yaml"
if kyverno apply policies/images/public-images.yaml --resource "$work/tag-only.yaml" >"$work/denied.log" 2>&1; then
  fail "an image without a digest is accepted"
fi

# Every profile renders; only prod bootstraps a service account, because prod refuses password grants.
for profile in local local-lite ci prod; do
  helm template keycloak "$chart" --namespace keycloak -f "$chart/values-$profile.yaml" >"$work/$profile.yaml" ||
    fail "profile $profile does not render"
  if [[ "$profile" == prod ]]; then
    grep -q 'value: "https://[a-z-]*\.example\.test"' "$work/$profile.yaml" || fail "prod: the address must be invented and use TLS"
    grep -q 'value: "bootstrap"' < <(grep -A1 -x ' *- name: KC_BOOTSTRAP_ADMIN_CLIENT_ID' "$work/$profile.yaml") ||
      fail "prod: no bootstrap service account"
    grep -q 'secretKeyRef:' < <(grep -A2 -x ' *- name: KC_BOOTSTRAP_ADMIN_CLIENT_SECRET' "$work/$profile.yaml") ||
      fail "prod: the client secret is not taken from a Secret"
    grep -q '^kind: NetworkPolicy$' "$work/$profile.yaml" || fail "prod: no network policy"
  elif grep -q 'KC_BOOTSTRAP_ADMIN_CLIENT' "$work/$profile.yaml"; then
    fail "$profile: unexpected bootstrap service account"
  fi
done

# local: the login page is behind the platform gateway over HTTPS, with smaller memory.
local="$work/local.yaml"
grep -q 'value: "https://keycloak\.localhost:8443"' "$local" || fail "local: the issuer is not https://keycloak.localhost:8443"
for want in '^kind: HTTPRoute$' '- "keycloak\.localhost"' 'sectionName: https' 'value: /realms/platform\}' 'value: /resources\}'; do
  grep -Eq -- "$want" "$local" || fail "local route: no $want"
done
if grep -Eq 'value: /(admin|realms/master)?\}' "$local"; then fail "local route publishes the admin console or the master realm"; fi
grep -q 'memory: 512Mi' "$local" || fail "local: Keycloak memory is not reduced"
for server in mcp-search mcp-calc; do
  grep -q "app.kubernetes.io/name: $server$" "$local" || fail "signing keys are closed to $server"
done
if grep -q '^kind: HTTPRoute$' "$work/ci.yaml"; then fail "ci: unexpected route"; fi
app=clusters/local/apps/keycloak.yaml
[[ -f $app ]] || fail "$app is missing"
for want in 'path: platform/security/keycloak$' 'valueFiles: \[values.yaml, values-local.yaml\]' 'namespace: keycloak$'; do
  grep -Eq -- "$want" "$app" || fail "$app: no $want"
done
grep -q 'https://assistant\.localhost:8443/oauth/openid/callback' infra/envs/local/services/main.tf ||
  fail "the chat client does not allow the local chat address"
grep -q '^    - assistant\.localhost$' platform/network/ingress/values-local.yaml || fail "the certificate does not name assistant.localhost"

echo "PASS: Keycloak chart"
