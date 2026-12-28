#!/usr/bin/env bash
# Перевіряє порт шлюзу для кожного профілю; Docker і кластер не потрібні.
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
echo "PASS: up"
