#!/usr/bin/env bash
# API access of the administrator without Keycloak (003 US4, FR-007); AIP_LIVE=1 uses the running local cluster.
set -euo pipefail

repo=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
# AIP_ACCESS_ROOT points at another copy of talos/ and scripts/local/up.sh, to prove the check can fail
root=${AIP_ACCESS_ROOT:-$repo}

fail() {
  echo "FAIL: $*" >&2
  exit 1
}

# the API servers accept certificates without any identity provider only while no login method needs one
[[ -f $root/talos/local/cluster.yaml && -f $root/talos/prod/controlplane.yaml ]] || fail "no Talos configuration under $root"
found=$(grep -rnIiE --exclude='*.md' 'oidc-|authentication-config|authentication-token-webhook|AuthenticationConfiguration' "$root/talos") || true
[[ -z $found ]] || fail "the API server depends on an identity provider: $found"
# shellcheck disable=SC2016 # the text of up.sh is searched, not expanded
grep -qE '^[[:space:]]*talosctl .* kubeconfig "\$KUBECONFIG"' "$root/scripts/local/up.sh" ||
  fail "scripts/local/up.sh does not take the local kubeconfig from Talos"
echo "PASS: the Talos and Kubernetes APIs are configured for certificate access"

if [[ ${AIP_LIVE:-} != 1 ]]; then
  echo "NOT CHECKED: the login itself needs AIP_LIVE=1 and the local cluster"
  exit 0
fi

[[ -n ${KUBECONFIG:-} && -n ${TALOSCONFIG:-} ]] || fail "set KUBECONFIG and TALOSCONFIG of the local cluster"
[[ $(kubectl config current-context) == *@ai-platform-* ]] || fail "KUBECONFIG does not point to an ai-platform cluster"

# only the names of the credential fields are read out, never their values
kubectl config view --raw --minify -o json | python3 -I -c '
import json, sys
fields = sorted(json.load(sys.stdin)["users"][0]["user"])
if fields != ["client-certificate-data", "client-key-data"]:
    sys.exit(f"FAIL: the kubeconfig does not log in by certificate alone: {fields}")
'
[[ $(kubectl auth can-i '*' '*' --all-namespaces) == yes ]] || fail "the certificate has no administrator rights"
node=$(kubectl get nodes -l node-role.kubernetes.io/control-plane -o jsonpath='{.items[0].status.addresses[?(@.type=="InternalIP")].address}')
[[ -n $node ]] || fail "no control plane node"
talosctl -n "$node" version >/dev/null || fail "the Talos API refused the certificate"
echo "PASS: Kubernetes and Talos APIs answer to certificates, without Keycloak"
