#!/usr/bin/env bash
# Run: bash tests/cluster/doctor_test.sh (no Docker needed, every external command is stubbed)
set -euo pipefail

repo=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
doctor=$repo/scripts/local/doctor.sh
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT

pin() { awk -F'"' -v key="$1" '$0 ~ "^" key " *=" {print $2; exit}' "$repo/mise.toml"; }
talos_version=$(pin talosctl)
kubectl_version=$(pin kubectl)
helm_version=$(pin helm)
mise_version=$(pin min_version)

fail() { echo "FAIL: $*" >&2; cat "$tmp/out" >&2 || true; exit 1; }

stub() { # name body
  printf '#!/bin/bash\n%s\n' "$2" >"$tmp/bin/$1"
  chmod +x "$tmp/bin/$1"
}

# a healthy machine; each case breaks one thing, stub bodies expand inside the stubs
# shellcheck disable=SC2016
reset() {
  rm -rf "${tmp:?}/bin"
  mkdir -p "$tmp/bin" "$tmp/docker-root"
  local tool
  for tool in bash awk sed grep sort head tail cat dirname basename wc tr env; do
    ln -s "$(command -v "$tool")" "$tmp/bin/$tool"
  done
  stub docker 'case "$1" in
  info) [[ -z ${STUB_DOCKER_DOWN:-} ]] || exit 1; echo "${STUB_DOCKER_ROOT}" ;;
  ps) printf "%s" "${STUB_NODES:-}" ;;
  *) echo "unexpected docker $*" >&2; exit 99 ;;
esac'
  stub df 'printf "Filesystem 1024-blocks Used Available Capacity Mounted\n/dev/x 1 1 %s 1%% /\n" "$(( ${STUB_DISK_GB:-200} * 1048576 ))"'
  stub ss 'printf "%s\n" "${STUB_SS:-}"'
  stub make 'echo "GNU Make 4.3"'
  stub mise "echo \"\${STUB_MISE:-$mise_version} linux-x64 (2026-12-24)\""
  stub talosctl "printf 'Client:\n\tTag:         v%s\n\tGo version:  go1.26.12\n' \"\${STUB_TALOS:-$talos_version}\""
  stub kubectl "printf 'Client Version: v%s\nKustomize Version: v5.8.1\n' \"\${STUB_KUBECTL:-$kubectl_version}\""
  stub helm "echo \"v\${STUB_HELM:-$helm_version}+gcd79a89\""
  meminfo 64 32
}

meminfo() { # total-GiB available-GiB
  printf 'MemTotal: %s kB\nMemFree: 1000 kB\nMemAvailable: %s kB\n' $(($1 * 1048576)) $(($2 * 1048576)) >"$tmp/meminfo"
}

run() { # [VAR=value...]
  status=0
  env -i PATH="$tmp/bin" AIP_MEMINFO="$tmp/meminfo" STUB_DOCKER_ROOT="$tmp/docker-root" "$@" \
    "$tmp/bin/bash" "$doctor" >"$tmp/out" 2>&1 || status=$?
}

passes() { [[ $status -eq 0 ]] || fail "$1: exit $status"; echo "ok: $1"; }
rejects() { # name text...
  local name=$1 text
  shift
  [[ $status -eq 1 ]] || fail "$name: exit $status, expected 1"
  for text in "$@"; do
    grep -qF -- "$text" "$tmp/out" || fail "$name: no '$text' in output"
  done
  echo "ok: $name"
}

[[ -x $doctor ]] || { echo "FAIL: scripts/local/doctor.sh is missing or not executable" >&2; exit 1; }

for profile in local local-lite ci; do
  reset
  run PROFILE=$profile
  passes "healthy machine, $profile"
done

reset
meminfo 64 5
for profile in local local-lite ci; do
  run PROFILE=$profile
  rejects "little available memory despite large total, $profile" "memory" "5.0 GiB" "needs"
done
meminfo 16 9
run PROFILE=ci
passes "ci fits into less memory than local"
run PROFILE=local
rejects "local needs more memory than ci" "memory"
run PROFILE=local AIP_MIN_MEMORY_GB=8
passes "memory threshold override"

reset
run STUB_DISK_GB=3
rejects "little disk" "disk" "3.0 GiB" "$tmp/docker-root"
run STUB_DISK_GB=3 AIP_MIN_DISK_GB=2
passes "disk threshold override"
run STUB_DOCKER_ROOT="$tmp/no-such-dir"
rejects "docker root invisible on the host" "disk" "$tmp/no-such-dir"

reset
for address in 127.0.0.1:8080 '*:8080' '[::]:8080' 0.0.0.0:8080; do
  run AIP_PORTS="8081 8080" STUB_SS="LISTEN 0 4096 $address 0.0.0.0:*"
  rejects "busy port on $address" "port 8080"
  grep -qF "port 8081 is busy" "$tmp/out" && fail "free port 8081 reported"
done
run AIP_PORTS=80 STUB_SS='LISTEN 0 4096 127.0.0.1:8080 0.0.0.0:*
LISTEN 0 4096 127.0.0.80:53 0.0.0.0:*'
passes "port number that is only part of another one"
run STUB_SS='LISTEN 0 4096 *:6443 *:*'
passes "no ports are required by default"
grep -qi "no fixed host ports" "$tmp/out" || fail "empty port list is not reported"

for tool in docker make mise talosctl kubectl helm ss; do
  reset
  rm "$tmp/bin/$tool"
  run AIP_PORTS=80
  rejects "missing $tool" "$tool is not installed"
done

reset
run STUB_TALOS=1.13.0
rejects "wrong talosctl version" "talosctl 1.13.0" "$talos_version"
run STUB_KUBECTL=1.30.1
rejects "wrong kubectl version" "kubectl 1.30.1" "$kubectl_version"
run STUB_HELM=3.0.0
rejects "wrong helm version" "helm 3.0.0" "$helm_version"
run STUB_MISE=2025.1.1
rejects "old mise" "mise 2025.1.1" "$mise_version"
run STUB_MISE=2099.1.1
passes "newer mise than min_version"
run STUB_DOCKER_DOWN=1
rejects "docker daemon is not running" "Docker daemon"

reset
meminfo 16 1
rm "$tmp/bin/helm"
run STUB_DISK_GB=1 STUB_TALOS=1.0.0 AIP_PORTS=8080 STUB_SS='LISTEN 0 1 *:8080 *:*'
rejects "all problems in one run" "memory" "disk" "port 8080" "helm is not installed" "talosctl 1.0.0"

reset
meminfo 16 1
run STUB_NODES=$'a\nb\nc\n' AIP_PORTS=8080 STUB_SS='LISTEN 0 1 *:8080 *:*'
passes "running cluster does not fail on its own memory and ports"
grep -qi "already running" "$tmp/out" || fail "skipped checks are not reported"
run STUB_NODES=$'a\n'
rejects "partly running cluster is still checked" "memory"
run PROFILE=ci STUB_NODES=$'a\n'
passes "running ci cluster has one node"

reset
run PROFILE=prod
rejects "unknown profile" "unknown PROFILE: prod"

echo "PASS"
