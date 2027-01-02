#!/usr/bin/env bash
# Checks the prod node configuration without the cloud and without a cluster.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/../.."

fail() {
  echo "FAIL: $*" >&2
  exit 1
}

schematic=talos/prod/gpu-schematic.yaml
[[ -f "$schematic" ]] || fail "$schematic: no GPU image definition"

# The Image Factory schematic ID equals the sha256 of the canonical file, so that file has no comments.
gpu_id="$(sha256sum "$schematic" | cut -d' ' -f1)"

for extension in nvidia-open-gpu-kernel-modules nvidia-container-toolkit nvidia-fabricmanager; do
  grep -Eq "^ +- siderolabs/$extension-production\$" "$schematic" ||
    fail "$schematic: $extension from the production branch is required"
done
if grep -Eq 'nonfree-kmod|-lts$' "$schematic"; then
  fail "$schematic: mixed driver branches or module types"
fi

echo "PASS: GPU image, schematic $gpu_id"

config=talos/prod
[[ -x "$config/generate.sh" ]] || fail "$config/generate.sh: no configuration generator"

mkdir -p .local
work="$(mktemp -d "$PWD/.local/talos-prod-test.XXXXXX")"
trap 'rm -rf "$work"' EXIT

endpoint=https://10.10.1.11:6443
"$config/generate.sh" "$endpoint" "$work" shared:h200 shared-preemptible:h200 code:h200 >/dev/null

controlplane="$work/controlplane.yaml"
pool="$work/shared.yaml"
[[ -f "$controlplane" && -f "$pool" ]] || fail "node configurations were not created"

# Only check names are printed, because the files contain keys.
has() { grep -Eq -- "$2" "$1" || fail "$(basename "$1"): expected $3"; }
lacks() { ! grep -Eq -- "$2" "$1" || fail "$(basename "$1"): must not contain $3"; }

for file in "$controlplane" "$pool"; do
  has "$file" '^filesystemType: virtiofs$' "shared weights filesystem"
  has "$file" 'tag: weights$' "mount tag weights"
  # The cloud_init_user_data limit in Nebius.
  (($(wc -c <"$file") <= 32768)) || fail "$(basename "$file"): larger than 32768 bytes"
done

lacks "$controlplane" '^kind: KubeFlannelCNIConfig$' "built-in CNI"
lacks "$controlplane" 'kube-proxy:v' "kube-proxy"
lacks "$controlplane" 'node-role.kubernetes.io/control-plane: NoSchedule' "a ban on pods on system nodes"
has "$controlplane" 'factory\.talos\.dev/nocloud-installer/376567988ad370138ad8b2698212367b8edcb69b5fd68c80be1f2ec7d603b4ba:v1\.14\.9@sha256:[0-9a-f]{64}$' "pinned installer without extensions"
lacks "$controlplane" '^kind: KernelModuleConfig$' "GPU modules"

has "$pool" "factory\\.talos\\.dev/nocloud-installer/$gpu_id:v1\\.14\\.9@sha256:[0-9a-f]{64}\$" "installer of the same schematic"
for module in nvidia nvidia_uvm nvidia_drm nvidia_modeset; do
  has "$pool" "^name: $module\$" "kernel module $module"
done
# shellcheck disable=SC2016
has "$pool" 'provider-id: .?\$\{PROVIDER_ID\}' 'providerID substituted by the adapter'
# shellcheck disable=SC2016
has "$pool" '^hostname: .?\$\{NODE_NAME\}' 'server name substituted by the adapter'
has "$pool" 'ai-platform/pool: shared$' "pool label"
# Time-slicing only on the general pool (005 T037); a dedicated pool gives a pod whole cards.
slicing='nvidia\.com/device-plugin\.config: shared$'
has "$pool" "$slicing" "time-slicing label of the general pool"
has "$work/shared-preemptible.yaml" "$slicing" "time-slicing label of the preemptible general pool"
lacks "$work/code.yaml" 'nvidia\.com/device-plugin\.config' "time-slicing label on a dedicated pool"
lacks "$controlplane" 'nvidia\.com/device-plugin\.config' "time-slicing label on system nodes"
has "$pool" 'ai-platform/gpu-type: h200$' "GPU type label"
has "$pool" 'key: nvidia.com/gpu$' "taint GPU"

# The validator sees what the node will receive after the adapter's substitution.
# shellcheck disable=SC2016
sed -e 's|\${PROVIDER_ID}|nebius://computeinstance-e00test|' -e 's|\${NODE_NAME}|example-shared-1|' "$pool" >"$work/rendered.yaml"
for file in "$controlplane" "$work/rendered.yaml"; do
  talosctl validate --mode cloud --strict --config "$file" >/dev/null || fail "$(basename "$file"): talosctl validate"
done

# A repeated run does not change the cluster secrets.
first="$(sha256sum "$work/secrets.yaml")"
"$config/generate.sh" "$endpoint" "$work" shared:h200 >/dev/null
[[ "$(sha256sum "$work/secrets.yaml")" == "$first" ]] || fail "a repeated run recreated the secrets"
[[ "$(stat -c %a "$work/secrets.yaml")" == 600 ]] || fail "secrets.yaml is accessible to others besides the owner"

if "$config/generate.sh" "$endpoint" "$work" broken >/dev/null 2>&1; then
  fail "a pool without a GPU type was accepted"
fi

# Prints the only document of a kind; the files contain keys, so other documents are never shown.
document() {
  awk -v kind="kind: $2" '
    /^---$/ { if (hit) printf "%s", doc; doc = ""; hit = 0; next }
    $0 == kind { hit = 1 }
    { doc = doc $0 "\n" }
    END { if (hit) printf "%s", doc }
  ' "$1"
}

audit="$work/audit.yaml"
document "$controlplane" KubeAuditPolicyConfig >"$audit"
has "$audit" 'level: Metadata$' "audit of every request"
has "$audit" '- RequestReceived$' "one record per request"
[[ "$(grep -c 'level: ' "$audit")" == 2 ]] || fail "audit policy: expected exactly the health rule and the Metadata rule"
lacks "$audit" 'level: Request' "request or response bodies in the audit log"

authn="$work/authn.yaml"
document "$controlplane" KubeAuthenticationConfig >"$authn"
has "$authn" 'jwt: \[\]$' "no token login without an issuer"

issuer=https://sso.example.test/realms/platform
OIDC_ISSUER_URL="$issuer" OIDC_CLIENT_ID=example-kubectl "$config/generate.sh" "$endpoint" "$work" >/dev/null
document "$controlplane" KubeAuthenticationConfig >"$authn"
has "$authn" "url: $issuer\$" "the issuer"
has "$authn" '- example-kubectl$' "the audience"
[[ "$(grep -c "prefix: ['\"]\?oidc:" "$authn")" == 2 ]] || fail "users and groups from tokens need the prefix oidc:"
has "$authn" "expression: .*platform-admins.* in claims\.groups" "login limited to platform-admins"
[[ "$(grep -cE '^ +- path: ' "$authn")" == 3 ]] || fail "anonymous access must stay limited to the three health paths"
[[ "$(grep -c 'issuer:' "$authn")" == 1 ]] || fail "expected one issuer"
talosctl validate --mode cloud --strict --config "$controlplane" >/dev/null || fail "OIDC: talosctl validate"

printf -- '-----BEGIN CERTIFICATE-----\nZXhhbXBsZQ==\n-----END CERTIFICATE-----\n' >"$work/ca.pem"
OIDC_ISSUER_URL="$issuer" OIDC_CLIENT_ID=example-kubectl OIDC_CA_FILE="$work/ca.pem" \
  "$config/generate.sh" "$endpoint" "$work" >/dev/null
document "$controlplane" KubeAuthenticationConfig >"$authn"
has "$authn" 'ZXhhbXBsZQ==' "the CA of the issuer"

for bad in "OIDC_ISSUER_URL=$issuer" "OIDC_CLIENT_ID=example-kubectl" \
  "OIDC_ISSUER_URL=http://sso.example.test OIDC_CLIENT_ID=example-kubectl"; do
  # shellcheck disable=SC2086
  if env $bad "$config/generate.sh" "$endpoint" "$work" >/dev/null 2>&1; then
    fail "incomplete or plain HTTP OIDC settings were accepted"
  fi
done

echo "PASS: prod node configuration"
