#!/usr/bin/env bash
# Generates initial passwords in the local OpenBao: generate | summary | password <user>
set -euo pipefail
umask 077

repo=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
profile=${PROFILE:-local}
users_file=$repo/clusters/local/users.yaml
timeout=${AIP_SECRETS_TIMEOUT:-900}

die() { echo "bootstrap-secrets.sh: $*" >&2; exit 1; }

case $profile in
  local | local-lite) ;;
  *) die "profile $profile is not local: test accounts exist only in local and local-lite" ;;
esac
action=${1:-generate}
case $action in
  generate | summary | password) ;;
  *) die "unknown action: $action (generate, summary, password <user>)" ;;
esac
[[ $timeout =~ ^[0-9]+$ ]] || die "AIP_SECRETS_TIMEOUT must be a number of seconds"

# Always the kubeconfig of the local cluster, never the inherited one
cluster=${AIP_CLUSTER:-ai-platform-local}
kubeconfig=${AIP_DIR:-$repo/.local/$cluster}/kubeconfig
[[ -f $kubeconfig ]] || die "no $kubeconfig, create the cluster first"
k() { kubectl --kubeconfig "$kubeconfig" "$@"; }

users() { sed -n 's/^  - username: //p' "$users_file"; }
groups_of() { awk -v user="$1" '$1 == "-" {found = $3 == user} found && $1 == "groups:" {sub(/^ *groups: /, ""); print; exit}' "$users_file"; }

wait_openbao() {
  local deadline=$((SECONDS + timeout))
  until [[ $(k -n openbao get pod openbao-0 -o 'jsonpath={.status.conditions[?(@.type=="Ready")].status}' 2>/dev/null) == True ]]; do
    ((SECONDS < deadline)) || die "OpenBao is not ready after $timeout s, see the openbao application in Argo CD"
    sleep 5
  done
}

# The token lives 10 minutes and travels only through stdin.
login() {
  token=$(k -n openbao create token openbao-local --audience openbao --duration 10m |
    k -n openbao exec -i openbao-0 -- bao write -field=token auth/kubernetes/login role=local-accounts jwt=-) ||
    die "cannot log in to OpenBao as local-accounts; storage initialized before this role existed must be recreated (platform/security/openbao/README.md)"
}

# Creates the value only if the path is empty (cas=0), so a second run keeps every password.
ensure_password() {
  local path=local/$1 output
  # shellcheck disable=SC2016
  output=$({ printf '%s\n' "$token"; openssl rand -hex 16 | tr -d '\n'; } |
    k -n openbao exec -i openbao-0 -- sh -c 'read -r BAO_TOKEN; export BAO_TOKEN; bao kv put -cas=0 -mount=secret "$1" password=-' sh "$path" 2>&1) ||
    [[ $output == *"check-and-set parameter did not match"* ]] || die "cannot write $path: $output"
}

read_password() {
  # shellcheck disable=SC2016
  printf '%s\n' "$token" |
    k -n openbao exec -i openbao-0 -- sh -c 'read -r BAO_TOKEN; export BAO_TOKEN; bao kv get -mount=secret -field=password "$1"' sh "local/$1" ||
    die "cannot read local/$1 from OpenBao"
}

ensure_namespace() { k get namespace "$1" >/dev/null 2>&1 || k create namespace "$1" >/dev/null; }

# The manifest goes through stdin, so the value is in no argument list; an existing Secret is kept.
ensure_secret() { # namespace name type username password
  [[ -z $(k -n "$1" get secret "$2" --ignore-not-found -o name) ]] || return 0
  printf 'apiVersion: v1\nkind: Secret\nmetadata:\n  name: %s\n  namespace: %s\ntype: %s\nstringData:\n  username: %s\n  password: "%s"\n' \
    "$2" "$1" "$3" "$4" "$5" | k create -f - >/dev/null
}

generate() {
  local name database admin
  wait_openbao
  login
  for name in $(users); do ensure_password "user-$name"; done
  ensure_password keycloak-db
  ensure_password keycloak-admin
  database=$(read_password keycloak-db)
  admin=$(read_password keycloak-admin)
  ensure_namespace postgres
  ensure_namespace keycloak
  ensure_secret postgres keycloak-db kubernetes.io/basic-auth keycloak "$database"
  ensure_secret keycloak keycloak-db kubernetes.io/basic-auth keycloak "$database"
  ensure_secret keycloak keycloak-admin Opaque admin "$admin"
  echo "passwords are in OpenBao under secret/local/"
}

# address <namespace> <service> <local port> <service port> <scheme>: prints only installed services
address() {
  [[ -n $(k -n "$1" get service "$2" --ignore-not-found -o name) ]] || return 0
  echo "  $2: $5://localhost:$3  (kubectl -n $1 port-forward svc/$2 $3:$4)"
}

# gateway_address <namespace> <service> <host>: services the local gateway publishes
gateway_address() {
  [[ -n $(k -n "$1" get service "$2" --ignore-not-found -o name) ]] || return 0
  echo "  $2: https://$3.localhost:${AIP_GATEWAY_PORT:-8443}"
}

summary() {
  local name
  echo "Addresses (after the port-forward shown):"
  address argocd argocd-server 8081 443 https
  address monitoring grafana 3000 80 http
  if [[ $profile == local ]]; then
    gateway_address keycloak keycloak keycloak
    gateway_address librechat librechat assistant
  else
    address keycloak keycloak 8080 8080 http
  fi
  echo "Test accounts (user, groups):"
  for name in $(users); do echo "  $name $(groups_of "$name")"; done
  echo "Password of one account: mise exec -- scripts/local/bootstrap-secrets.sh password <user>"
}

case $action in
  generate) generate ;;
  summary) summary ;;
  password)
    name=${2:-}
    grep -qxF -- "$name" <<<"$(users)" || die "unknown test user: $name"
    wait_openbao
    login
    read_password "user-$name"
    echo
    ;;
esac
