#!/usr/bin/env bash
# Creates the local OpenBao unseal key outside Git; "apply" stores it in the local cluster
set -euo pipefail
umask 077

repo=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
profile=${PROFILE:-local}
dir=${AIP_KEYS_DIR:-$repo/.local/openbao}

die() { echo "keys.sh: $*" >&2; exit 1; }

case $profile in
  local | local-lite | ci) ;;
  *) die "profile $profile is not local: prod unseals with KMS" ;;
esac
# Normalize first, so that "../" cannot leave .local
dir=$(realpath -m -- "$dir")
key=$dir/unseal.key
[[ $dir == */.local/* ]] || die "key directory must be inside a .local directory: $dir"
action=${1:-create}
[[ $action == create || $action == apply ]] || die "unknown action: $action (create, apply)"

# Look at the cluster before creating anything: a new key cannot open data sealed with another one
if [[ $action == apply ]]; then
  # Always the kubeconfig of the local cluster, never the inherited one
  cluster=${AIP_CLUSTER:-ai-platform-$([[ $profile == ci ]] && echo ci || echo local)}
  kubeconfig=${AIP_DIR:-$repo/.local/$cluster}/kubeconfig
  [[ -f $kubeconfig ]] || die "no $kubeconfig, create the cluster first"
  k() { kubectl --kubeconfig "$kubeconfig" "$@"; }
  stored=$(k -n openbao get secret openbao-unseal --ignore-not-found -o 'jsonpath={.data.unseal\.key}') ||
    die "cannot read secrets of the cluster"
  [[ -z $stored || -e $key ]] ||
    die "secret openbao/openbao-unseal exists but $key is missing; restore the file or remove the local cluster"
fi

if [[ ! -e $key ]]; then
  mkdir -p "$dir"
  chmod 700 "$dir"
  new=$(mktemp "$dir/.unseal.XXXXXX")
  trap 'rm -f "$new"' EXIT
  head -c 32 /dev/urandom >"$new"
  # ln fails if another run has created the key meanwhile, so it is never replaced
  ln "$new" "$key" 2>/dev/null || [[ -e $key ]] || die "cannot create $key"
fi
[[ $(stat -c %s "$key") -eq 32 ]] || die "$key is not a 32-byte key; restore it or remove the local cluster"
chmod 600 "$key"

if [[ $action == create ]]; then
  echo "$key"
  exit
fi

k get namespace openbao >/dev/null 2>&1 || k create namespace openbao >/dev/null
if [[ -z $stored ]]; then
  # create, not apply: apply would copy the key into an annotation
  k -n openbao create secret generic openbao-unseal --from-file=unseal.key="$key" >/dev/null
  echo "secret openbao/openbao-unseal created"
elif [[ $stored == "$(base64 -w0 "$key")" ]]; then
  echo "secret openbao/openbao-unseal is up to date"
else
  die "secret openbao/openbao-unseal holds another key; replacing it would make the data unreadable"
fi
