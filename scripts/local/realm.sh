#!/usr/bin/env bash
# Applies the Keycloak realm of the local profile and sets the test users' passwords (003/T014)
set -euo pipefail
umask 077

repo=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
profile=${PROFILE:-local}
port=${AIP_KEYCLOAK_PORT:-8080}
root=$repo/infra/envs/local/services

die() { echo "realm.sh: $*" >&2; exit 1; }

case $profile in
  local | local-lite) ;;
  *) die "profile $profile is not local: prod applies the realm from infra/envs/prod/services" ;;
esac
[[ $port =~ ^[0-9]{1,5}$ ]] || die "AIP_KEYCLOAK_PORT must be a port number: $port"

# Always the kubeconfig of the local cluster, never the inherited one
cluster=${AIP_CLUSTER:-ai-platform-local}
dir=${AIP_DIR:-$repo/.local/$cluster}
[[ $dir == */.local/* ]] || die "state directory must be inside a .local directory: $dir"
[[ -f $dir/kubeconfig ]] || die "no $dir/kubeconfig, create the cluster first"
k() { kubectl --kubeconfig "$dir/kubeconfig" "$@"; }

apps=${AIP_APPS_DIR:-$repo/clusters/$profile/apps}
timeout=${AIP_KEYCLOAK_TIMEOUT:-900}
[[ $timeout =~ ^[0-9]+$ ]] || die "AIP_KEYCLOAK_TIMEOUT must be a number of seconds"
find_keycloak() { k -n keycloak get deployment keycloak --ignore-not-found -o name; }
deployment=$(find_keycloak) || die "cannot read the cluster"
if [[ -z $deployment && ! -f $apps/keycloak.yaml ]]; then
  echo "realm skipped: Keycloak is not installed (003/T013)"
  exit
fi
# An installed Keycloak may not exist yet: Argo CD creates it after OpenBao.
deadline=$((SECONDS + timeout))
while [[ -z $deployment ]]; do
  ((SECONDS < deadline)) || die "Keycloak was not created after $timeout s, see the keycloak application in Argo CD"
  sleep 5
  deployment=$(find_keycloak) || die "cannot read the cluster"
done
for tool in tofu curl jq; do
  command -v "$tool" >/dev/null || die "$tool is not installed (run through mise exec)"
done
k -n keycloak rollout status deployment/keycloak --timeout=600s >/dev/null || die "Keycloak is not ready"

admin_field() { k -n keycloak get secret keycloak-admin -o "jsonpath={.data.$1}" | base64 -d; }
admin=$(admin_field username) || die "cannot read secret keycloak/keycloak-admin"
password=$(admin_field password) || die "cannot read secret keycloak/keycloak-admin"

# Another server on the port would receive the administrator password.
! (exec 3<>"/dev/tcp/127.0.0.1/$port") 2>/dev/null || die "port $port is busy, free it or set AIP_KEYCLOAK_PORT"
url=http://localhost:$port
# exec, so that $! is kubectl itself and not a subshell of the k function
kubectl --kubeconfig "$dir/kubeconfig" -n keycloak port-forward svc/keycloak "$port:8080" >/dev/null &
forward=$!
trap 'kill "$forward" 2>/dev/null || true; wait "$forward" 2>/dev/null || true' EXIT
deadline=$((SECONDS + 60))
until curl -fsS -o /dev/null "$url/realms/master" 2>/dev/null; do
  kill -0 "$forward" 2>/dev/null || die "port-forward to Keycloak stopped"
  ((SECONDS < deadline)) || die "Keycloak does not answer on $url"
  sleep 1
done

# The state holds client secrets, so it stays next to the other local state.
export TF_DATA_DIR=$dir/tofu-services
services() { KEYCLOAK_USER=$admin KEYCLOAK_PASSWORD=$password tofu -chdir="$root" "$@" -input=false -no-color; }
services init -lockfile=readonly -backend-config="path=$dir/keycloak.tfstate" >/dev/null || die "tofu init failed"
services apply -auto-approve -var "keycloak_url=$url" || die "tofu apply failed"

# Admin tokens of master live a minute, so each user gets a new one; values go through stdin.
admin_token() {
  printf %s "$password" |
    curl -fsS -d grant_type=password -d client_id=admin-cli --data-urlencode "username=$admin" \
      --data-urlencode password@- "$url/realms/master/protocol/openid-connect/token" | jq -er .access_token
}
api() { curl -fsS -H @<(printf 'Authorization: Bearer %s\n' "$token") "$@"; }

mapfile -t names < <(sed -n 's/^  - username: //p' "$repo/clusters/local/users.yaml")
for name in "${names[@]}"; do
  value=$(PROFILE=$profile AIP_CLUSTER=$cluster AIP_DIR=$dir "$repo/scripts/local/bootstrap-secrets.sh" password "$name")
  [[ $value =~ ^[0-9a-f]+$ ]] || die "unexpected password format for $name in OpenBao"
  token=$(admin_token) || die "cannot log in to Keycloak as the administrator"
  id=$(api "$url/admin/realms/platform/users?username=$name&exact=true" | jq -er '.[0].id') || die "user $name is not in the realm"
  printf '{"type":"password","temporary":false,"value":"%s"}' "$value" |
    api -X PUT -H 'Content-Type: application/json' --data-binary @- "$url/admin/realms/platform/users/$id/reset-password" ||
    die "cannot set the password of $name"
done
echo "realm applied, test users have their passwords"
