#!/usr/bin/env bash
# Creates or resumes the local Talos cluster; PROFILE is local, local-lite or ci
set -euo pipefail

repo=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
profile=${PROFILE:-local}
case $profile in
  local | local-lite) talos_dir=$repo/talos/local ;;
  ci) talos_dir=$repo/talos/ci ;;
  *) echo "unknown PROFILE: $profile (local, local-lite, ci)" >&2; exit 1 ;;
esac
cluster=${AIP_CLUSTER:-ai-platform-$(basename "$talos_dir")}
cache=${AIP_CACHE:-ai-platform}
dir=${AIP_DIR:-$repo/.local/$cluster}
cache_dir=$repo/.local/cache/$cache
export KUBECONFIG=$dir/kubeconfig TALOSCONFIG=$dir/talosconfig
export HELM_CACHE_HOME=$cache_dir/helm/cache HELM_CONFIG_HOME=$cache_dir/helm/config HELM_DATA_HOME=$cache_dir/helm/data

talos_image=ghcr.io/siderolabs/talos:v1.14.8@sha256:3d5d3cc018e576651eeaa7e8175bce485baa96d522d17676510d3ec17b8d87b5
registry_image=docker.io/library/registry:3@sha256:b16f50434f3fc0f545c4b340b166b0d80f229c027859729bff1407396d006586
probe_image=docker.io/library/busybox:1.37@sha256:5b0da975d434fb4475a57a353c505122dffbe8b066b7414a3a4391e20bc41028
kubernetes_version=1.37.1
subnet=10.5.0.0/24
controlplane_ip=10.5.0.2

die() { echo "up.sh: $*" >&2; exit 1; }
stage() { echo "==> $*"; }
param() { sed -n "s/^# aip:$1=//p" "$talos_dir/cluster.yaml"; }
node_ids() { docker ps -aq --filter "label=talos.cluster.name=$cluster"; }

# Docker's DNS in Talos nodes asks host servers one by one, so a dead one delays every answer past the Talos timeout
resolver_patch() {
  local file=/run/systemd/resolve/resolv.conf candidates address working=()
  [[ -r $file ]] || file=/etc/resolv.conf
  candidates=${AIP_DNS:-$(awk '$1 == "nameserver" && $2 !~ /^127\./ && $2 !~ /:/ {print $2}' "$file")}
  for address in $candidates; do
    if docker run --rm --network "$cluster" "$probe_image" timeout 2 nslookup ghcr.io "$address" >/dev/null 2>&1; then
      working+=("$address")
    else
      echo "DNS server $address does not answer, skipped" >&2
    fi
  done
  ((${#working[@]})) || die "no DNS server answers, set AIP_DNS=\"<address> <address>\""
  printf 'apiVersion: v1alpha1\nkind: ResolverConfig\nnameservers:\n'
  printf '  - address: %s\n' "${working[@]}"
}

[[ $cluster == ai-platform* ]] || die "cluster name must start with ai-platform"
[[ $dir == */.local/* ]] || die "state directory must be inside a .local directory: $dir"
for tool in docker talosctl kubectl helm; do
  command -v "$tool" >/dev/null || die "$tool is not installed (run through mise exec)"
done
docker info >/dev/null 2>&1 || die "Docker is not running"
workers=$(param workers)
mkdir -p "$dir" "$cache_dir"
chmod 700 "$dir"

create_pid=
trap '[[ -z $create_pid ]] || kill "$create_pid" 2>/dev/null || true' EXIT

stage network
# labels make talosctl reuse this network, so the registry caches can start before the nodes
if existing=$(docker network inspect "$cluster" --format '{{range .IPAM.Config}}{{.Subnet}}{{end}} {{index .Labels "talos.cluster.name"}}' 2>/dev/null); then
  [[ $existing == "$subnet $cluster" ]] || die "network $cluster exists with other settings: $existing"
else
  docker network create --subnet "$subnet" --label talos.owned=true --label "talos.cluster.name=$cluster" "$cluster" >/dev/null ||
    die "cannot create network $cluster with subnet $subnet (is another cluster running?)"
fi

mirror_args=()
if [[ $(param mirrors) == true ]]; then
  stage registry caches
  mirror_args=(--config-patch "@$talos_dir/registry-mirrors.yaml")
  while read -r registry url; do
    name=$cluster-cache-${registry//./-}
    volume=$cache-cache-${registry//./-}
    address=${url#http://}
    upstream=https://$registry
    [[ $registry != docker.io ]] || upstream=https://registry-1.docker.io
    if docker container inspect "$name" >/dev/null 2>&1; then
      docker start "$name" >/dev/null
    else
      docker volume create --label "ai-platform.cache=$cache" "$volume" >/dev/null
      docker run -d --name "$name" --network "$cluster" --ip "${address%:*}" --memory 256m \
        --label "ai-platform.cache=$cache" --label "ai-platform.cluster=$cluster" \
        -v "$volume:/var/lib/registry" \
        -e "REGISTRY_PROXY_REMOTEURL=$upstream" -e REGISTRY_PROXY_TTL=0 \
        "$registry_image" >/dev/null
    fi
  done < <(awk '/^name:/ {name = $2} /- url:/ {print name, $3}' "$talos_dir/registry-mirrors.yaml")
fi

stage nodes
if [[ $(node_ids | wc -l) -eq $((workers + 1)) && -s $TALOSCONFIG ]]; then
  echo "all nodes exist, keeping them"
  # shellcheck disable=SC2046
  docker start $(node_ids) >/dev/null
else
  if [[ -n $(node_ids) ]]; then
    echo "removing an incomplete set of nodes"
    # shellcheck disable=SC2046
    docker rm -f -v $(node_ids) >/dev/null
  fi
  rm -rf "${dir:?}/state"
  rm -f "$TALOSCONFIG" "$KUBECONFIG"
  resolver_patch >"$dir/resolver.yaml"
  talosctl cluster create docker --name "$cluster" --state "$dir/state" --talosconfig-destination "$TALOSCONFIG" \
    --host-ip 127.0.0.1 --subnet "$subnet" --image "$talos_image" --kubernetes-version "$kubernetes_version" \
    --workers "$workers" --cpus-controlplanes "$(param cpus)" --cpus-workers "$(param cpus)" \
    --memory-controlplanes "$(param memory)" --memory-workers "$(param memory)" \
    --config-patch-controlplanes "@$talos_dir/cluster.yaml" --config-patch "@$dir/resolver.yaml" "${mirror_args[@]}" >"$dir/create.log" 2>&1 &
  create_pid=$!
fi

# create waits for Ready nodes, which needs Cilium, so it keeps running while we install it
stage kubernetes API
deadline=$((SECONDS + 900))
until [[ -s $TALOSCONFIG ]] &&
  endpoint=$(docker port "$cluster-controlplane-1" 6443/tcp 2>/dev/null) &&
  talos_endpoint=$(docker port "$cluster-controlplane-1" 50000/tcp 2>/dev/null) &&
  talosctl config endpoint "$talos_endpoint" >/dev/null 2>&1 &&
  talosctl -n "$controlplane_ip" kubeconfig "$KUBECONFIG" --force --merge=false >/dev/null 2>&1 &&
  kubectl config set-cluster "$(kubectl config view -o jsonpath='{.clusters[0].name}')" --server "https://$endpoint" >/dev/null &&
  kubectl get --raw=/readyz >/dev/null 2>&1; do
  if [[ -n $create_pid ]] && ! kill -0 "$create_pid" 2>/dev/null; then
    wait "$create_pid" || { tail -n 20 "$dir/create.log" >&2; die "talosctl cluster create failed, see $dir/create.log"; }
    create_pid=
  fi
  # a run interrupted before bootstrap is finished here; a bootstrapped cluster rejects it
  if [[ -z $create_pid && -s $TALOSCONFIG ]]; then talosctl -n "$controlplane_ip" bootstrap >/dev/null 2>&1 || true; fi
  ((SECONDS < deadline)) || die "Kubernetes API is not ready after 15 minutes"
  sleep 3
done

install_chart() { # release source-dir
  local release=$1 source=$2 chart=$cache_dir/charts/$1
  mkdir -p "$chart"
  # keep charts/ with the downloaded dependency, replace everything that comes from git
  rm -rf "${chart:?}/templates"
  cp -R "${source:?}/." "${chart:?}/"
  rm -f "${chart:?}/network-policy.yaml"
  if grep -q '^dependencies:' "$chart/Chart.yaml"; then
    awk '/repository:/ {print $2}' "$chart/Chart.yaml" | while read -r url; do
      helm repo add "$release" "$url" --force-update >/dev/null 2>&1 || echo "chart repository $url is unreachable" >&2
    done
    # the downloaded chart is kept, so a repeated run works without the chart repository
    [[ $(helm dependency list "$chart") =~ [[:space:]]ok[[:space:]] ]] || helm dependency build "$chart" >/dev/null
  fi
  # an interrupted install leaves a pending release that blocks the next upgrade
  if [[ -n $(helm list -n kube-system --pending -q --filter "^$release\$") ]]; then
    helm uninstall "$release" -n kube-system --wait >/dev/null
  fi
  helm upgrade --install "$release" "$chart" -n kube-system --wait --timeout 15m >/dev/null
}

stage cilium
install_chart cilium "$repo/platform/network/cilium"

stage nodes ready
if [[ -n $create_pid ]]; then
  wait "$create_pid" || { tail -n 20 "$dir/create.log" >&2; die "talosctl cluster create failed, see $dir/create.log"; }
  create_pid=
fi
nodes_deadline=$((SECONDS + 600))
until [[ $(kubectl get nodes --no-headers | wc -l) -eq $((workers + 1)) ]]; do
  ((SECONDS < nodes_deadline)) || die "not all nodes registered"
  sleep 3
done
kubectl wait --for=condition=Ready nodes --all --timeout=600s
# after a resume nothing else waits for DNS
kubectl -n kube-system rollout status deployment/coredns --timeout=600s

stage storage
install_chart local-path "$repo/platform/data/storage/local"
kubectl apply -f "$repo/platform/data/storage/local/network-policy.yaml"
kubectl -n local-path-storage rollout status deployment/local-path-provisioner --timeout=600s

stage finished
echo "KUBECONFIG=$KUBECONFIG"
