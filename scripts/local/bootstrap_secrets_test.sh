#!/usr/bin/env bash
# Checks bootstrap-secrets.sh against a stub cluster and a stub OpenBao; no cluster needed.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/../.."
repo=$PWD
script=$repo/scripts/local/bootstrap-secrets.sh
chart=platform/security/openbao

fail() {
  echo "FAIL: $*" >&2
  exit 1
}

[[ -x $script ]] || fail "scripts/local/bootstrap-secrets.sh is missing or not executable"

mkdir -p .local
work=$(mktemp -d "$repo/.local/bootstrap-test.XXXXXX")
trap 'rm -rf "${work:?}"' EXIT
mkdir -p "$work/bin" "$work/kv" "$work/objects" "$work/.local/cluster"
: >"$work/.local/cluster/kubeconfig"

cat >"$work/bin/kubectl" <<'STUB'
#!/usr/bin/env bash
set -euo pipefail
printf 'kubectl %s\n' "$*" >>"$STUB/argv"
[[ $1 == --kubeconfig && $2 == "$STUB/.local/cluster/kubeconfig" ]] || { echo "foreign kubeconfig" >&2; exit 1; }
shift 2
ns=default
[[ $1 != -n ]] || { ns=$2; shift 2; }
case "$1 $2" in
  "get namespace") [[ -e $STUB/objects/namespace-$3 ]] ;;
  "create namespace") : >"$STUB/objects/namespace-$3" ;;
  "get pod") [[ -z ${STUB_NOT_READY:-} ]] && echo True ;;
  "get secret") [[ ! -e $STUB/objects/$ns.$3 ]] || echo "secret/$3" ;;
  "get service") [[ $3 != argocd-server && $3 != keycloak && $3 != librechat ]] || echo "service/$3" ;;
  "create token") echo stub-jwt ;;
  "create -f")
    manifest=$(cat)
    name=$(sed -n 's/^  name: //p' <<<"$manifest")
    target=$(sed -n 's/^  namespace: //p' <<<"$manifest")
    printf '%s\n' "$manifest" >"$STUB/objects/$target.$name" ;;
  "exec -i")
    while [[ $1 != -- ]]; do shift; done
    shift
    exec "$@" ;;
  *) echo "unexpected kubectl call: $*" >&2; exit 1 ;;
esac
STUB

cat >"$work/bin/bao" <<'STUB'
#!/usr/bin/env bash
set -euo pipefail
printf 'bao %s\n' "$*" >>"$STUB/argv"
case "$1 $2" in
  "write -field=token")
    [[ $* == *"role=local-accounts"* && $(cat) == stub-jwt ]] || exit 2
    [[ -z ${STUB_NO_ROLE:-} ]] || { echo "invalid role name" >&2; exit 2; }
    echo stub-token ;;
  "kv put")
    [[ ${BAO_TOKEN:-} == stub-token && $3 == -cas=0 && $4 == -mount=secret && $6 == password=- ]] || exit 2
    file=$STUB/kv/${5//\//_}
    [[ -z ${STUB_PUT_DENIED:-} ]] || { echo "permission denied" >&2; exit 2; }
    [[ ! -e $file ]] || { echo "check-and-set parameter did not match the current version" >&2; exit 2; }
    cat >"$file" ;;
  "kv get")
    [[ ${BAO_TOKEN:-} == stub-token && $3 == -mount=secret && $4 == -field=password ]] || exit 2
    cat "$STUB/kv/${5//\//_}" ;;
  *) echo "unexpected bao call: $*" >&2; exit 2 ;;
esac
STUB
chmod +x "$work/bin/kubectl" "$work/bin/bao"

run() {
  PATH="$work/bin:$PATH" STUB=$work AIP_DIR=$work/.local/cluster KUBECONFIG=/nonexistent AIP_SECRETS_TIMEOUT=0 "$script" "$@"
}

mapfile -t users < <(sed -n 's/^  - username: //p' clusters/local/users.yaml)
((${#users[@]} == 11)) || fail "expected 11 test users"

run generate >"$work/generate.log" 2>&1 || fail "generate failed: $(cat "$work/generate.log")"
for name in "${users[@]/#/user-}" keycloak-admin keycloak-db; do
  [[ -s $work/kv/local_$name ]] || fail "no password for $name in OpenBao"
  [[ $(cat "$work/kv/local_$name") =~ ^[0-9a-f]{32}$ ]] || fail "$name: the password is not 32 random hex characters"
done
(($(for f in "$work"/kv/*; do cat "$f"; echo; done | sort -u | wc -l) == 13)) || fail "passwords repeat"
for object in postgres.keycloak-db keycloak.keycloak-db keycloak.keycloak-admin; do
  [[ -s $work/objects/$object ]] || fail "Secret $object was not created"
done
grep -qF "$(cat "$work/kv/local_keycloak-db")" "$work/objects/keycloak.keycloak-db" || fail "keycloak-db does not hold the OpenBao value"
grep -qx 'type: kubernetes.io/basic-auth' "$work/objects/postgres.keycloak-db" || fail "keycloak-db must be basic-auth"

before=$(cat "$work"/kv/* "$work"/objects/*)
run generate >>"$work/generate.log" 2>&1 || fail "second generate failed: $(cat "$work/generate.log")"
[[ $(cat "$work"/kv/* "$work"/objects/*) == "$before" ]] || fail "a second run changed a password"

run summary >"$work/summary.log" 2>&1 || fail "summary failed: $(cat "$work/summary.log")"
for user in "${users[@]}"; do grep -qw -- "$user" "$work/summary.log" || fail "summary does not list $user"; done
grep -qF 'https://localhost:8081' "$work/summary.log" || fail "summary does not show the Argo CD address"
grep -qF 'localhost:3000' "$work/summary.log" && fail "summary shows a service that is not installed"
for url in https://keycloak.localhost:8443 https://assistant.localhost:8443; do
  grep -qF "$url" "$work/summary.log" || fail "summary does not show $url"
done
grep -qF 'bootstrap-secrets.sh password' "$work/summary.log" || fail "summary does not say how to read a password"

for file in "$work"/kv/*; do
  if grep -qF -- "$(cat "$file")" "$work/generate.log" "$work/summary.log" "$work/argv"; then
    fail "a password reached the output or the command line"
  fi
done

[[ $(run password test-support) == "$(cat "$work/kv/local_user-test-support")" ]] || fail "password does not print the stored value"
if run password nobody >/dev/null 2>&1; then fail "password accepted an unknown user"; fi

# rejected <reason> <command...>: the script must fail and name the reason
rejected() {
  local reason=$1
  shift
  if "$@" >"$work/rejected.log" 2>&1; then fail "succeeded although expected: $reason"; fi
  grep -qF -- "$reason" "$work/rejected.log" || fail "expected '$reason': $(cat "$work/rejected.log")"
}
export STUB_NOT_READY=1
rejected 'OpenBao is not ready' run generate
unset STUB_NOT_READY
export STUB_NO_ROLE=1
rejected 'cannot log in to OpenBao' run generate
unset STUB_NO_ROLE
export STUB_PUT_DENIED=1
rejected 'cannot write' run generate
unset STUB_PUT_DENIED
export PROFILE=prod
rejected 'not local' run generate
unset PROFILE

# --- the login role exists only in the local profile ---
python3 - "$chart" <<'PY' || fail "OpenBao chart: see above"
import pathlib, re, sys
chart = pathlib.Path(sys.argv[1])
read = lambda name: (chart / name).read_text(encoding="utf-8")
local = read("values-local.yaml")
for want in ('initialize "local-accounts"', "auth/kubernetes/role/local-accounts", "secret/data/local/*", '"openbao-local"'):
    assert want in local, f"values-local.yaml: no {want}"
for name in ("values.yaml", "values-prod.yaml"):
    assert not re.search(r"local-accounts|secret/data/local/", read(name)), f"{name} grants the local role"
assert ".Values.bootstrap.profileConfig" in read("templates/config.yaml"), "config.yaml ignores the profile blocks"
assert "name: openbao-local" in read("templates/writer.yaml"), "no ServiceAccount openbao-local"
PY

grep -qF 'bootstrap-secrets.sh" generate' scripts/local/up.sh || fail "up.sh does not generate the passwords"
grep -qF 'bootstrap-secrets.sh" summary' scripts/local/up.sh || fail "up.sh does not show the accounts"
echo "PASS: bootstrap secrets"
