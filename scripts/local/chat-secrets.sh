#!/usr/bin/env bash
# Creates the Secrets of the local chat demo after the Keycloak realm; existing values are kept (007 T006).
set -euo pipefail
umask 077

repo=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
profile=${PROFILE:-local}

die() { echo "chat-secrets.sh: $*" >&2; exit 1; }

[[ $profile == local ]] || die "profile $profile has no chat demo"
cluster=${AIP_CLUSTER:-ai-platform-local}
dir=${AIP_DIR:-$repo/.local/$cluster}
[[ $dir == */.local/* ]] || die "state directory must be inside a .local directory: $dir"
[[ -f $dir/kubeconfig ]] || die "no $dir/kubeconfig, create the cluster first"
k() { kubectl --kubeconfig "$dir/kubeconfig" "$@"; }

# the state is the one scripts/local/realm.sh wrote
clients=$(TF_DATA_DIR=$dir/tofu-services tofu -chdir="$repo/infra/envs/local/services" output -no-color -json client_secrets) ||
  die "cannot read the client secrets, run scripts/local/realm.sh first"
oidc=$(jq -er .chat <<<"$clients") || die "the realm has no secret for the client chat"

ensure_namespace() { k get namespace "$1" >/dev/null 2>&1 || k create namespace "$1" >/dev/null; }
exists() { [[ -n $(k -n "$1" get secret "$2" --ignore-not-found -o name) ]]; }
random() { openssl rand -hex "$1" | tr -d '\n'; }
# manifests go through stdin, so no value is in an argument list
secret() { # namespace name type key value...
  local namespace=$1 name=$2 type=$3
  shift 3
  {
    printf 'apiVersion: v1\nkind: Secret\nmetadata:\n  name: %s\n  namespace: %s\ntype: %s\nstringData:\n' "$name" "$namespace" "$type"
    while (($#)); do
      printf '  %s: "%s"\n' "$1" "$2"
      shift 2
    done
  } | k create -f - >/dev/null
}

ensure_namespace librechat

if ! exists librechat librechat-mongodb; then
  secret librechat librechat-mongodb Opaque username librechat password "$(random 16)"
fi
if exists librechat librechat; then
  # a recreated realm has a new client secret
  printf '{"data":{"oidc-client-secret":"%s"}}' "$(printf %s "$oidc" | base64 | tr -d '\n')" |
    k -n librechat patch secret librechat --type merge --patch-file /dev/stdin >/dev/null
else
  database=$(k -n librechat get secret librechat-mongodb -o 'jsonpath={.data.password}' | base64 -d)
  [[ -n $database ]] || die "cannot read the database password"
  secret librechat librechat Opaque \
    creds-key "$(random 32)" creds-iv "$(random 16)" \
    jwt-secret "$(random 32)" jwt-refresh-secret "$(random 32)" session-secret "$(random 32)" \
    oidc-client-secret "$oidc" gateway-api-key "$(random 16)" \
    mongo-uri "mongodb://librechat:$database@librechat-mongodb:27017/LibreChat?authSource=admin"
fi

# indexer writes the vector index, search only reads it
qdrant_key() { k -n qdrant get secret qdrant-api-keys -o "jsonpath={.data.$1}" | base64 -d; }
write_key=$(qdrant_key api-key) && [[ -n $write_key ]] || die "cannot read the keys of Qdrant"
read_key=$(qdrant_key read-only-api-key) && [[ -n $read_key ]] || die "cannot read the keys of Qdrant"
for namespace in postgres indexer mcp; do ensure_namespace "$namespace"; done
exists postgres indexer-db ||
  secret postgres indexer-db kubernetes.io/basic-auth username indexer password "$(random 16)"
if ! exists indexer indexer; then
  database=$(k -n postgres get secret indexer-db -o 'jsonpath={.data.password}' | base64 -d)
  [[ -n $database ]] || die "cannot read the password of indexer-db"
  secret indexer indexer Opaque qdrant-api-key "$write_key" \
    database-url "postgres://indexer:$database@indexer-db-rw.postgres.svc:5432/indexer?sslmode=require"
fi
exists mcp search || secret mcp search Opaque qdrant-api-key "$read_key"

# the public certificate of the local CA, which the chat trusts for https://keycloak.localhost
ca=$(k -n ingress get secret local-ca -o 'jsonpath={.data.ca\.crt}' | base64 -d) || die "cannot read the local CA"
[[ -n $ca ]] || die "the local CA is empty, see the ingress application in Argo CD"
{
  printf 'apiVersion: v1\nkind: ConfigMap\nmetadata:\n  name: local-ca\n  namespace: librechat\ndata:\n  ca.crt: |\n'
  while IFS= read -r line; do printf '    %s\n' "$line"; done <<<"$ca"
} | k apply --server-side --force-conflicts -f - >/dev/null

echo "Secrets of the chat are ready"
