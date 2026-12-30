#!/usr/bin/env bash
# Checks realm.sh against stubs of the cluster, OpenTofu and the Keycloak API; no cluster needed.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/../.."
repo=$PWD
script=$repo/scripts/local/realm.sh

fail() {
  echo "FAIL: $*" >&2
  exit 1
}

[[ -x $script ]] || fail "scripts/local/realm.sh is missing or not executable"

mkdir -p .local
work=$(mktemp -d "$repo/.local/realm-test.XXXXXX")
trap 'rm -rf "${work:?}"' EXIT
mkdir -p "$work/bin" "$work/.local/cluster" "$work/passwords"
: >"$work/.local/cluster/kubeconfig"
admin_password=$(head -c 16 /dev/urandom | od -An -tx1 | tr -d ' \n')

cat >"$work/bin/kubectl" <<'STUB'
#!/usr/bin/env bash
set -euo pipefail
printf 'kubectl %s\n' "$*" >>"$STUB/argv"
[[ $1 == --kubeconfig && $2 == "$STUB/.local/cluster/kubeconfig" ]] || { echo "foreign kubeconfig" >&2; exit 1; }
shift 2
case "$*" in
  "-n keycloak get deployment keycloak"*) [[ -n ${STUB_NO_KEYCLOAK:-} ]] || echo deployment.apps/keycloak ;;
  "-n keycloak rollout status"*) ;;
  *"get secret keycloak-admin"*"data.username"*) printf admin | base64 -w0 ;;
  *"get secret keycloak-admin"*"data.password"*) printf %s "$STUB_ADMIN_PASSWORD" | base64 -w0 ;;
  "-n keycloak port-forward"*) echo $$ >"$STUB/forward.pid"; exec sleep 60 ;;
  # password lookups of bootstrap-secrets.sh
  "-n openbao get pod"*) echo True ;;
  "-n openbao create token"*) echo stub-jwt ;;
  *"bao write"*) cat >/dev/null; echo stub-token ;;
  *"bao kv get"*)
    cat >/dev/null
    name=${!#}
    file=$STUB/passwords/${name#local/}
    [[ -e $file ]] || head -c 16 /dev/urandom | od -An -tx1 | tr -d ' \n' >"$file"
    cat "$file" ;;
  *) echo "unexpected kubectl call: $*" >&2; exit 1 ;;
esac
STUB

cat >"$work/bin/tofu" <<'STUB'
#!/usr/bin/env bash
set -euo pipefail
printf 'tofu %s\n' "$*" >>"$STUB/argv"
printf 'data_dir=%s user=%s password=%s\n' "${TF_DATA_DIR:-}" "${KEYCLOAK_USER:-}" "${KEYCLOAK_PASSWORD:-}" >>"$STUB/tofu.env"
[[ $* != *apply* || -z ${STUB_APPLY_FAILS:-} ]] || exit 1
STUB

cat >"$work/bin/curl" <<'STUB'
#!/usr/bin/env bash
set -euo pipefail
printf 'curl %s\n' "$*" >>"$STUB/argv"
url=${!#}
case $url in
  */realms/master) ;;
  */realms/master/protocol/openid-connect/token) [[ $(cat) == "$STUB_ADMIN_PASSWORD" ]] && echo '{"access_token":"stub-access"}' ;;
  */users\?username=*) name=${url#*username=}; printf '[{"id":"id-%s"}]\n' "${name%%&*}" ;;
  */reset-password)
    user=${url%/reset-password}
    cat >"$STUB/reset-${user##*/id-}" ;;
  *) echo "unexpected curl call: $url" >&2; exit 1 ;;
esac
STUB
chmod +x "$work"/bin/*

run() {
  PATH="$work/bin:$PATH" STUB=$work STUB_ADMIN_PASSWORD=$admin_password AIP_DIR=$work/.local/cluster \
    KUBECONFIG=/nonexistent AIP_KEYCLOAK_PORT=${port:-28980} "$script"
}

mkdir -p "$work/apps"
STUB_NO_KEYCLOAK=1 AIP_APPS_DIR=$work/apps run >"$work/skip.log" 2>&1 || fail "without Keycloak the run must succeed: $(cat "$work/skip.log")"
grep -qF 'Keycloak is not installed' "$work/skip.log" || fail "the skip has no reason"
[[ ! -e $work/tofu.env ]] || fail "tofu ran without Keycloak"

# Argo CD creates an installed Keycloak after OpenBao, so its absence is not a skip.
: >"$work/apps/keycloak.yaml"
if STUB_NO_KEYCLOAK=1 AIP_APPS_DIR=$work/apps AIP_KEYCLOAK_TIMEOUT=0 run >"$work/late.log" 2>&1; then fail "skipped an installed Keycloak"; fi
grep -qF 'Keycloak was not created' "$work/late.log" || fail "unexpected reason: $(cat "$work/late.log")"

run >"$work/apply.log" 2>&1 || fail "apply failed: $(cat "$work/apply.log")"
grep -qF "tofu -chdir=$repo/infra/envs/local/services init" "$work/argv" || fail "no init of the local services root"
grep -qF -- "-backend-config=path=$work/.local/cluster/keycloak.tfstate" "$work/argv" || fail "the state must stay under .local"
grep -q -- '-lockfile=readonly' "$work/argv" || fail "the provider lock file may change"
grep -qF 'keycloak_url=http://localhost:28980' "$work/argv" || fail "apply does not use the port-forward"
grep -qF "data_dir=$work/.local/cluster/tofu-services user=admin password=$admin_password" "$work/tofu.env" ||
  fail "tofu did not get the administrator from the Secret"
mapfile -t users < <(sed -n 's/^  - username: //p' clusters/local/users.yaml)
for user in "${users[@]}"; do
  [[ -s $work/reset-$user ]] || fail "no password set for $user"
  grep -qF "\"value\":\"$(cat "$work/passwords/user-$user")\"" "$work/reset-$user" || fail "$user got another password than in OpenBao"
  grep -qF '"temporary":false' "$work/reset-$user" || fail "$user: the password is temporary"
done
for value in "$admin_password" stub-access "$(cat "$work/passwords/user-test-hr")"; do
  if grep -qF -- "$value" "$work/argv" "$work/apply.log"; then fail "a secret reached the command line or the output"; fi
done
if kill -0 "$(cat "$work/forward.pid")" 2>/dev/null; then fail "the port-forward is left running"; fi

if STUB_APPLY_FAILS=1 run >"$work/failed.log" 2>&1; then fail "a failed apply is reported as success"; fi
grep -qF 'tofu apply failed' "$work/failed.log" || fail "no reason for the failed apply: $(cat "$work/failed.log")"
if kill -0 "$(cat "$work/forward.pid")" 2>/dev/null; then fail "the port-forward survives a failed apply"; fi

# A busy port may belong to another server, which must not receive the administrator password.
python3 -c 'import socket, time; s = socket.socket(); s.bind(("127.0.0.1", 28981)); s.listen(); time.sleep(30)' &
listener=$!
sleep 1
if port=28981 run >"$work/busy.log" 2>&1; then kill "$listener"; fail "used a busy port"; fi
kill "$listener"
grep -qF 'port 28981 is busy' "$work/busy.log" || fail "unexpected reason: $(cat "$work/busy.log")"

if PROFILE=prod run >"$work/prod.log" 2>&1; then fail "accepted the prod profile"; fi
grep -qF 'not local' "$work/prod.log" || fail "unexpected reason: $(cat "$work/prod.log")"

grep -qF 'scripts/local/realm.sh"' scripts/local/up.sh || fail "up.sh does not apply the realm"
echo "PASS: realm"
