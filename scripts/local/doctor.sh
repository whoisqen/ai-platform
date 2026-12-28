#!/usr/bin/env bash
# Checks free memory, disk, ports and tool versions before the local cluster; PROFILE is local, local-lite or ci
set -euo pipefail
export LC_ALL=C

repo=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
profile=${PROFILE:-local}

# thresholds are assumptions until T016 measures them; only the local-lite memory figure comes from README
case $profile in
  local) memory_gb=12 disk_gb=30 nodes=3 default_cluster=ai-platform-local ;;
  local-lite) memory_gb=12 disk_gb=20 nodes=3 default_cluster=ai-platform-local ;;
  ci) memory_gb=8 disk_gb=10 nodes=1 default_cluster=ai-platform-ci ;;
  *) echo "doctor.sh: unknown PROFILE: $profile (local, local-lite, ci)" >&2; exit 1 ;;
esac
memory_gb=${AIP_MIN_MEMORY_GB:-$memory_gb}
disk_gb=${AIP_MIN_DISK_GB:-$disk_gb}
cluster=${AIP_CLUSTER:-$default_cluster}
# the cluster publishes random host ports, so no port is required until the ingress gateway exists
ports=${AIP_PORTS:-}
meminfo=${AIP_MEMINFO:-/proc/meminfo}

problems=0
problem() { echo "FAIL: $*" >&2; problems=$((problems + 1)); }
ok() { echo "ok: $*"; }
gib() { awk -v kib="$1" 'BEGIN {printf "%.1f", kib / 1048576}'; }
below() { awk -v kib="$1" -v gb="$2" 'BEGIN {exit !(kib < gb * 1048576)}'; }
pin() { awk -F'"' -v key="$1" '$0 ~ "^" key " *=" {print $2; exit}' "$repo/mise.toml"; }
installed() {
  command -v "$1" >/dev/null && return 0
  problem "$1 is not installed${2:+ ($2)}"
  return 1
}
# first X.Y.Z in the output of the command
version_of() { "$@" 2>/dev/null | grep -oE '[0-9]+\.[0-9]+\.[0-9]+' | head -n 1 || true; }

check_tool() { # name version-arguments...
  local tool=$1 wanted found
  shift
  wanted=$(pin "$tool")
  installed "$tool" "run mise install, then mise exec --" || return 0
  found=$(version_of "$tool" "$@")
  if [[ $found == "$wanted" ]]; then
    ok "$tool $found"
  else
    problem "$tool ${found:-of unknown version} found, mise.toml needs $wanted (run mise install, then mise exec --)"
  fi
}

installed make || true
if installed mise; then
  wanted=$(pin min_version)
  found=$(version_of mise --version)
  if [[ -n $found && $(printf '%s\n%s\n' "$wanted" "$found" | sort -V | head -n 1) == "$wanted" ]]; then
    ok "mise $found"
  else
    problem "mise ${found:-of unknown version} found, $wanted or newer is needed"
  fi
fi
check_tool talosctl version --client
check_tool kubectl version --client
check_tool helm version --short

docker_root=
running=0
if installed docker; then
  if docker_root=$(docker info --format '{{.DockerRootDir}}' 2>/dev/null); then
    ok "Docker daemon answers"
    running=$(docker ps -q --filter "label=talos.cluster.name=$cluster" | wc -l)
  else
    docker_root=
    problem "Docker daemon does not answer (is it running and do you have access to it?)"
  fi
fi

if [[ -n $docker_root ]]; then
  if [[ ! -d $docker_root ]]; then
    problem "cannot check disk: Docker data directory $docker_root is not visible on this host"
  else
    # the second line of df -P, the header is localized
    free=$(df -Pk "$docker_root" | awk 'NR == 2 {print $4}')
    if below "$free" "$disk_gb"; then
      problem "not enough disk: $(gib "$free") GiB free at $docker_root, profile $profile needs $disk_gb GiB"
    else
      ok "disk: $(gib "$free") GiB free at $docker_root"
    fi
  fi
fi

# a running cluster already holds its memory and ports, so a repeated make local must not fail on them
if ((running >= nodes)); then
  ok "cluster $cluster is already running, memory and port checks skipped"
else
  available=
  [[ ! -r $meminfo ]] || available=$(awk '$1 == "MemAvailable:" {print $2}' "$meminfo")
  if [[ -z $available ]]; then
    problem "cannot read available memory from $meminfo"
  elif below "$available" "$memory_gb"; then
    problem "not enough memory: $(gib "$available") GiB available, profile $profile needs $memory_gb GiB"
  else
    ok "memory: $(gib "$available") GiB available"
  fi

  if [[ -z $ports ]]; then
    ok "ports: no fixed host ports are required"
  elif installed ss; then
    if listening=$(ss -Hltn); then
      for port in $ports; do
        if awk -v port="$port" '{n = split($4, part, ":"); if (part[n] == port) found = 1} END {exit !found}' <<<"$listening"; then
          problem "port $port is busy"
        else
          ok "port $port is free"
        fi
      done
    else
      problem "cannot list listening ports with ss"
    fi
  fi
fi

if ((problems)); then
  echo "doctor.sh: $problems problem(s) found for profile $profile" >&2
  exit 1
fi
echo "doctor.sh: profile $profile is ready"
