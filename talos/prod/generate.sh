#!/usr/bin/env bash
# Generates prod node configuration; the output contains cluster keys and is not committed.
set -euo pipefail

usage() {
  echo "Usage: $0 <https://address:6443> <directory> [<pool>:<GPU type> ...]" >&2
  echo "Optional: OIDC_ISSUER_URL and OIDC_CLIENT_ID (both or neither), OIDC_CA_FILE" >&2
  exit 2
}

[[ $# -ge 2 && "$1" == https://*:6443 ]] || usage
endpoint="$1"
out="$2"
shift 2
for pool in "$@"; do
  [[ "$pool" =~ ^[a-z0-9]([a-z0-9-]*[a-z0-9])?:[a-z0-9-]+$ ]] || usage
done

issuer="${OIDC_ISSUER_URL:-}"
client="${OIDC_CLIENT_ID:-}"
ca="${OIDC_CA_FILE:-}"
if [[ -n "$issuer$client$ca" ]]; then
  [[ "$issuer" =~ ^https://[A-Za-z0-9._:/-]+$ && "$client" =~ ^[A-Za-z0-9._-]+$ ]] || usage
  [[ -z "$ca" || -s "$ca" ]] || usage
fi

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cluster="${CLUSTER_NAME:-ai-platform}"
talos_version=v1.14.9
installer=factory.talos.dev/nocloud-installer
system_image="$installer/376567988ad370138ad8b2698212367b8edcb69b5fd68c80be1f2ec7d603b4ba:$talos_version@sha256:14f0d6a93e27e92c1f6896eff2a3f19d3936309e6228becf4b74387ce17ce70b"
gpu_image="$installer/$(sha256sum "$here/gpu-schematic.yaml" | cut -d' ' -f1):$talos_version@sha256:d45698b14c2ae76687f6d04504f0e088339d70aa7cb3fdc4d04241aa8d8969cf"

umask 077
mkdir -p "$out"
[[ -f "$out/secrets.yaml" ]] || talosctl gen secrets -o "$out/secrets.yaml"

generate() {
  local type="$1" target="$2" image="$3"
  shift 3
  talosctl gen config "$cluster" "$endpoint" \
    --with-secrets "$out/secrets.yaml" \
    --talos-version "$talos_version" \
    --install-image "$image" \
    --install-disk /dev/vda \
    --with-docs=false --with-examples=false \
    --output-types "$type" --output "$target" --force \
    "$@" >/dev/null
}

# The patch replaces the whole configuration, so the limit of anonymous access is repeated here.
oidc=()
if [[ -n "$issuer" ]]; then
  patch="apiVersion: v1alpha1
kind: KubeAuthenticationConfig
configuration:
  anonymous:
    enabled: true
    conditions:
      - path: /livez
      - path: /readyz
      - path: /healthz
  jwt:
    - issuer:
        url: $issuer
        audiences:
          - $client"
  if [[ -n "$ca" ]]; then
    patch+="
        certificateAuthority: |
$(sed 's/^/          /' "$ca")"
  fi
  # Only platform-admins may log in; the prefix matches the bindings of platform/security/admin-access.
  patch+="
      claimValidationRules:
        - expression: \"'platform-admins' in claims.groups\"
          message: only platform-admins may log in
      claimMappings:
        username:
          claim: preferred_username
          prefix: 'oidc:'
        groups:
          claim: groups
          prefix: 'oidc:'"
  oidc=(--config-patch "$patch")
fi

generate controlplane "$out/controlplane.yaml" "$system_image" \
  --config-patch "@$here/all-nodes.yaml" --config-patch "@$here/controlplane.yaml" ${oidc[@]+"${oidc[@]}"}
generate talosconfig "$out/talosconfig" "$system_image"

for pool in "$@"; do
  name="${pool%%:*}"
  labels="apiVersion: v1alpha1
kind: KubeNodeConfig
labels:
  ai-platform/pool: $name
  ai-platform/gpu-type: ${pool#*:}"
  # The device plugin slices a card only where this label is set; dedicated pools give whole cards.
  if [[ "$name" == shared || "$name" == shared-preemptible ]]; then
    labels+="
  nvidia.com/device-plugin.config: shared"
  fi
  generate worker "$out/$name.yaml" "$gpu_image" \
    --config-patch "@$here/all-nodes.yaml" --config-patch "@$here/gpu-worker.yaml" --config-patch "$labels"
done

echo "Configuration written to $out"
