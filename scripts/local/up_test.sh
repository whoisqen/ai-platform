#!/usr/bin/env bash
# Checks the gateway port for every profile; no Docker or cluster needed.
set -euo pipefail

up=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/up.sh

fail() { echo "FAIL: $*" >&2; exit 1; }

check() { # name expected [VAR=value...]
  local name=$1 expected=$2 got
  shift 2
  got=$(env -u AIP_GATEWAY_PORT "$@" bash "$up" cluster-args) || fail "$name: up.sh cluster-args failed"
  [[ $got == "$expected" ]] || fail "$name: got '$got', expected '$expected'"
  echo "ok: $name"
}

published=$'--exposed-ports\n8443:8443/tcp'
check "local publishes the gateway port" "$published" PROFILE=local
check "local-lite publishes the gateway port" "$published" PROFILE=local-lite
check "ci publishes nothing" "" PROFILE=ci
check "the host port can be changed" $'--exposed-ports\n18443:8443/tcp' PROFILE=local AIP_GATEWAY_PORT=18443
if AIP_GATEWAY_PORT='1,2:3' PROFILE=local bash "$up" cluster-args >/dev/null 2>&1; then
  fail "a value that is not a port is accepted"
fi
echo "ok: a value that is not a port is rejected"

memory() { PROFILE=$1 bash "$up" node-memory; }
[[ $(memory local) == "3GiB 4GiB" ]] || fail "local workers have no room for the chat demo: $(memory local)"
[[ $(memory local-lite) == "3GiB 3GiB" ]] || fail "local-lite memory changed: $(memory local-lite)"
[[ $(memory ci) == "6GiB 6GiB" ]] || fail "ci memory changed: $(memory ci)"
echo "ok: only local workers get more memory"

# "up.sh secrets" with a stub kubectl that knows no Secret and records every call and its input files
repo=$(dirname "$(dirname "$(dirname "$up")")")
mkdir -p "$repo/.local"
work=$(mktemp -d "$repo/.local/up-test.XXXXXX")
trap 'rm -rf "${work:?}"' EXIT
mkdir -p "$work/bin"
cat >"$work/bin/kubectl" <<'STUB'
#!/usr/bin/env bash
echo "$*" >>"$STUB_LOG"
# drain piped input, so that the writer does not die of SIGPIPE
[[ " $* " != *"/dev/stdin"* && " $* " != *" -f - "* ]] || cat >/dev/null
for arg in "$@"; do
  if [[ $arg == --from-file=*api-key=* ]]; then
    file=${arg#--from-file=}
    cat "${file#*=}" >"$STUB_DIR/${file%%=*}"
  fi
done
[[ " $* " != *" get secret "* || " $* " == *" --ignore-not-found "* ]]
STUB
chmod +x "$work/bin/kubectl"

secrets() { # profile
  local state=$work/.local/$1
  mkdir -p "$state" "$work/$1"
  touch "$state/kubeconfig"
  env PATH="$work/bin:$PATH" PROFILE="$1" AIP_DIR="$state" AIP_KEYS_DIR="$state/openbao" \
    STUB_LOG="$work/$1/log" STUB_DIR="$work/$1" bash "$up" secrets >/dev/null || fail "$1: up.sh secrets failed"
}

secrets local
grep -q -- '-n qdrant create secret generic qdrant-api-keys ' "$work/local/log" || fail "local: no Secret qdrant-api-keys"
for key in api-key read-only-api-key; do
  [[ $(cat "$work/local/$key" 2>/dev/null) =~ ^[0-9a-f]{64}$ ]] || fail "local: $key is not a random key"
done
[[ $(cat "$work/local/api-key") != "$(cat "$work/local/read-only-api-key")" ]] || fail "local: the two keys are equal"
for key in api-key read-only-api-key; do
  if grep -qF "$(cat "$work/local/$key")" "$work/local/log"; then fail "local: $key is on a command line"; fi
done
echo "ok: local gets random Qdrant keys outside the command line"
for profile in local-lite ci; do
  secrets "$profile"
  if grep -q qdrant "$work/$profile/log"; then fail "$profile: has no Qdrant, but got its Secret"; fi
done
echo "ok: only local gets the Qdrant Secret"
echo "PASS: up"
