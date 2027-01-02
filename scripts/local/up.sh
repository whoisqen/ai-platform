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
export PROFILE=$profile
export KUBECONFIG=$dir/kubeconfig TALOSCONFIG=$dir/talosconfig
export HELM_CACHE_HOME=$cache_dir/helm/cache HELM_CONFIG_HOME=$cache_dir/helm/config HELM_DATA_HOME=$cache_dir/helm/data

talos_image=ghcr.io/siderolabs/talos:v1.14.9@sha256:bc3380400bdb09415e2b652ec3ccd95bedad49bad7e36baca8df09c315e5f4ad
registry_image=docker.io/library/registry:3@sha256:b16f50434f3fc0f545c4b340b166b0d80f229c027859729bff1407396d006586
probe_image=docker.io/library/busybox:1.37@sha256:5b0da975d434fb4475a57a353c505122dffbe8b066b7414a3a4391e20bc41028
kubernetes_version=1.37.1
# index digests of the images Talos would otherwise pull by tag; update them together with kubernetes_version
kubelet_image=ghcr.io/siderolabs/kubelet:v1.37.1@sha256:3777bdaaa352e1f425dff9d8868a970923c66d0629bad16f935c41018a83d9d8
apiserver_image=registry.k8s.io/kube-apiserver:v1.37.1@sha256:e190f914a6cc21cab9268485d1ae7282fdeab1315ac64b668aa42d732fd1061d
controller_manager_image=registry.k8s.io/kube-controller-manager:v1.37.1@sha256:d470c1b85aebb466e971c06239cc6a31a4ac337a78600cef80375a79a1be1641
scheduler_image=registry.k8s.io/kube-scheduler:v1.37.1@sha256:b6e2474a6c20309f0df1e7337364281fda95c6a0722259ba7f032a1e177d3f29
# tags of these three follow the Talos release, not kubernetes_version
etcd_image=registry.k8s.io/etcd:v3.7.5@sha256:330f243d2836a7d6af3d0468c64d308b7db17cc932e0836fabb0f2e28518c58b
coredns_image=registry.k8s.io/coredns/coredns:v1.14.7@sha256:7efd3c635b03efd68c4e8398fc45f0d993d0e9ab016f72c1cefb0fd6d01aa286
pause_image=registry.k8s.io/pause:3.10.2@sha256:f548e0e8e3dc1896ca956272154dde3314e8cc4fde0a57577ee9fa1c63f5baf4
subnet=10.5.0.0/24
controlplane_ip=10.5.0.2
# the gateway listens on 8443 in the nodes; another host port is only for a machine where 8443 is taken
gateway_port=${AIP_GATEWAY_PORT:-8443}

die() { echo "up.sh: $*" >&2; exit 1; }
stage() { echo "==> $*"; }
param() { sed -n "s/^# aip:$1=//p" "$talos_dir/cluster.yaml"; }
node_ids() { docker ps -aq --filter "label=talos.cluster.name=$cluster"; }

# the chat demo runs only in local and needs more room on the workers
worker_memory() {
  local value=
  [[ $profile != local ]] || value=$(param worker-memory)
  echo "${value:-$(param memory)}"
}
# prints the memory of the control plane and of a worker and exits, used by up_test.sh
if [[ ${1:-} == node-memory ]]; then
  echo "$(param memory) $(worker_memory)"
  exit
fi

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

image_document() { # kind image
  printf -- '---\napiVersion: v1alpha1\nkind: %s\nimage: %s\n' "$1" "$2"
}
# Talos has no field for the pause image, so containerd gets it from a CRI config part
sandbox_document() {
  printf -- '---\nmachine:\n  files:\n    - path: /etc/cri/conf.d/20-customization.part\n      op: create\n      content: |\n'
  printf '        [plugins."io.containerd.cri.v1.images".pinned_images]\n          sandbox = "%s"\n' "$pause_image"
}
image_patch() { # all (every node) or controlplane
  case $1 in
    all)
      image_document KubeletConfig "$kubelet_image"
      sandbox_document
      ;;
    controlplane)
      image_document KubeAPIServerConfig "$apiserver_image"
      image_document KubeControllerManagerConfig "$controller_manager_image"
      image_document KubeSchedulerConfig "$scheduler_image"
      image_document KubeCoreDNSConfig "$coredns_image"
      printf -- '---\ncluster:\n  etcd:\n    image: %s\n' "$etcd_image"
      ;;
    *) die "unknown image patch: $1 (all, controlplane)" ;;
  esac
}
# prints a patch and exits, used by tests/images/cluster_images_test.sh
if [[ ${1:-} == image-patch ]]; then
  image_patch "${2:-}"
  exit
fi

# ci has no browser: it gets only the Gateway API CRDs, without host network, published port and DNS rewrite
cluster_args() {
  [[ $profile == ci ]] || printf -- '--exposed-ports\n%s:8443/tcp\n' "$gateway_port"
}
[[ $gateway_port =~ ^[0-9]{1,5}$ ]] || die "AIP_GATEWAY_PORT must be a port number: $gateway_port"
# prints the profile arguments of the cluster and exits, used by up_test.sh
if [[ ${1:-} == cluster-args ]]; then
  cluster_args
  exit
fi

# random keys of Agent Router, created once and kept only in the cluster
agent_router_seeds() {
  local namespace=envoy-gateway-system name
  kubectl create namespace "$namespace" --dry-run=client -o yaml | kubectl apply -f - >/dev/null
  # the gateway accepts routes only from labelled namespaces
  kubectl label namespace "$namespace" ai-platform/gateway-access=true --overwrite >/dev/null
  for name in ai-gateway-mcp-seed ai-gateway-file-id-seed; do
    kubectl -n "$namespace" get secret "$name" >/dev/null 2>&1 ||
      openssl rand -hex 32 | tr -d '\n' | kubectl -n "$namespace" create secret generic "$name" --from-file=seed=/dev/stdin >/dev/null
  done
}

# Secrets the applications need are created outside Git before Argo CD syncs them.
platform_secrets() {
  local keycloak=http://keycloak.invalid/realms/platform/protocol/openid-connect
  PROFILE=$profile AIP_CLUSTER=$cluster AIP_DIR=$dir "$repo/scripts/local/keys.sh" apply
  kubectl create namespace monitoring --dry-run=client -o yaml | kubectl apply -f - >/dev/null
  # placeholder values: Grafana starts, but nobody can log in until Keycloak exists
  kubectl -n monitoring get secret grafana-oidc >/dev/null 2>&1 ||
    kubectl -n monitoring create secret generic grafana-oidc \
      --from-file=secret-key=<(openssl rand -hex 32 | tr -d '\n') \
      --from-file=client-secret=<(openssl rand -hex 32 | tr -d '\n') \
      --from-literal=root-url=http://localhost:3000 \
      --from-literal=auth-url=$keycloak/auth \
      --from-literal=token-url=$keycloak/token \
      --from-literal=api-url=$keycloak/userinfo \
      --from-literal=jwks-url=$keycloak/certs >/dev/null
  if [[ $profile == local ]]; then
    qdrant_secret
    # the platform gateway accepts routes only from labelled namespaces
    gateway_namespace keycloak
    gateway_namespace librechat
  fi
}

gateway_namespace() {
  kubectl create namespace "$1" --dry-run=client -o yaml | kubectl apply -f - >/dev/null
  kubectl label namespace "$1" ai-platform/gateway-access=true --overwrite >/dev/null
}

# random API keys of the vector index, created once and kept only in the cluster
qdrant_secret() {
  kubectl create namespace qdrant --dry-run=client -o yaml | kubectl apply -f - >/dev/null
  kubectl -n qdrant get secret qdrant-api-keys >/dev/null 2>&1 ||
    kubectl -n qdrant create secret generic qdrant-api-keys \
      --from-file=api-key=<(openssl rand -hex 32 | tr -d '\n') \
      --from-file=read-only-api-key=<(openssl rand -hex 32 | tr -d '\n') >/dev/null
}

# the model image goes to the local registry; its tag is the hash of the only build input
publish_model_image() {
  local context=$repo/images/local-model tag reference push_address
  tag=df-$(sha256sum "$context/Dockerfile" | cut -c1-12)
  push_address=$("$repo/scripts/local/registry.sh" push-address)
  if curl -fsS -o /dev/null -H 'Accept: application/vnd.oci.image.index.v1+json' -H 'Accept: application/vnd.oci.image.manifest.v1+json' \
    -H 'Accept: application/vnd.docker.distribution.manifest.v2+json' "http://$push_address/v2/local-model/manifests/$tag" 2>/dev/null; then
    echo "local-model:$tag is already in the registry"
    return
  fi
  docker image inspect "local-model:$tag" >/dev/null 2>&1 || docker build -t "local-model:$tag" "$context"
  reference=$push_address/local-model:$tag
  docker tag "local-model:$tag" "$reference"
  docker push --quiet "$reference" >/dev/null
  docker rmi "$reference" >/dev/null
}

# publishes the model image and exits, used by scripts/local/dev.sh
if [[ ${1:-} == model-image ]]; then
  publish_model_image
  exit
fi

# creates the Secrets of an existing cluster and exits, used by scripts/ci/deploy.sh
if [[ ${1:-} == secrets ]]; then
  [[ -f $KUBECONFIG ]] || die "no $KUBECONFIG, create the cluster first"
  agent_router_seeds
  platform_secrets
  exit
fi

[[ $cluster == ai-platform* ]] || die "cluster name must start with ai-platform"
[[ $dir == */.local/* ]] || die "state directory must be inside a .local directory: $dir"
for tool in docker talosctl kubectl helm curl sha256sum openssl git; do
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

# Argo CD and make dev use these, backups use S3; ci starts no storage here, scripts/ci/ adds it later (002 T015, T016)
local_args=(--config-patch "@$dir/local-registry.yaml")
if [[ $profile != ci ]]; then
  stage local Git storage, registry and S3
  "$repo/scripts/local/git.sh" start
  "$repo/scripts/local/registry.sh" start
  "$repo/scripts/local/s3.sh" start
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
  if [[ $profile != ci ]]; then
    ports=$(docker inspect "$cluster-controlplane-1" --format '{{range $port, $_ := .HostConfig.PortBindings}}{{$port}} {{end}}')
    [[ " $ports " == *" 8443/tcp "* ]] || die "cluster $cluster has no gateway port, recreate it: make local-down, then make local"
  fi
  echo "all nodes exist, keeping them"
  # shellcheck disable=SC2046
  docker start $(node_ids) >/dev/null
else
  if [[ -n $(node_ids) ]]; then
    echo "removing an incomplete set of nodes"
    # shellcheck disable=SC2046
    docker rm -f -v $(node_ids) >/dev/null
  fi
  if [[ $profile != ci ]] && (exec 3<>"/dev/tcp/127.0.0.1/$gateway_port") 2>/dev/null; then
    die "port $gateway_port is busy, free it or set AIP_GATEWAY_PORT"
  fi
  mapfile -t profile_args < <(cluster_args)
  # kubelet settings of every node, only where the profile has them
  kubelet_args=()
  [[ ! -f $talos_dir/kubelet.yaml ]] || kubelet_args=(--config-patch "@$talos_dir/kubelet.yaml")
  rm -rf "${dir:?}/state"
  rm -f "$TALOSCONFIG" "$KUBECONFIG"
  resolver_patch >"$dir/resolver.yaml"
  image_patch all >"$dir/images.yaml"
  image_patch controlplane >"$dir/images-controlplane.yaml"
  "$repo/scripts/local/registry.sh" mirror-patch >"$dir/local-registry.yaml"
  talosctl cluster create docker --name "$cluster" --state "$dir/state" --talosconfig-destination "$TALOSCONFIG" \
    --host-ip 127.0.0.1 --subnet "$subnet" --image "$talos_image" --kubernetes-version "$kubernetes_version" \
    --workers "$workers" --cpus-controlplanes "$(param cpus)" --cpus-workers "$(param cpus)" \
    --memory-controlplanes "$(param memory)" --memory-workers "$(worker_memory)" \
    --config-patch-controlplanes "@$talos_dir/cluster.yaml" --config-patch "@$dir/resolver.yaml" \
    --config-patch "@$dir/images.yaml" --config-patch-controlplanes "@$dir/images-controlplane.yaml" "${mirror_args[@]}" "${local_args[@]}" "${kubelet_args[@]}" "${profile_args[@]}" >"$dir/create.log" 2>&1 &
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

install_chart() { # release source-dir helm-arguments...; CHART_NAMESPACE overrides kube-system
  local release=$1 source=$2 chart=$cache_dir/charts/$1 namespace=${CHART_NAMESPACE:-kube-system}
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
  if [[ -n $(helm list -n "$namespace" --pending -q --filter "^$release\$") ]]; then
    helm uninstall "$release" -n "$namespace" --wait >/dev/null
  fi
  helm upgrade --install "$release" "$chart" -n "$namespace" --create-namespace --wait --timeout 15m "${@:3}" >/dev/null
}

# downloaded once per cache; the checksum is verified on every run
gateway_api_crds() {
  local store=$cache_dir/gateway-api sum url file files=()
  mkdir -p "$store"
  while read -r sum url; do
    file=$store/$sum.yaml
    if ! echo "$sum  $file" | sha256sum --check --status 2>/dev/null; then
      curl -fsSL --retry 3 "$url" -o "$file.part" || die "$url is unreachable"
      echo "$sum  $file.part" | sha256sum --check --status || die "checksum mismatch: $url"
      mv "$file.part" "$file"
    fi
    files+=(-f "$file")
  done <"$repo/platform/network/cilium/files/gateway-api.sha256"
  kubectl apply --server-side "${files[@]}" >/dev/null
  kubectl wait --for=condition=Established "${files[@]}" --timeout=120s >/dev/null
}

# a running operator ignores CRDs that appeared after its start
had_crds=$(kubectl get crd gatewayclasses.gateway.networking.k8s.io --ignore-not-found -o name)
had_operator=$(kubectl -n kube-system get deployment cilium-operator --ignore-not-found -o name)
stage gateway API
gateway_api_crds

stage cilium
cilium_args=()
[[ $profile == ci ]] || cilium_args=(-f "$cache_dir/charts/cilium/values-local.yaml")
install_chart cilium "$repo/platform/network/cilium" "${cilium_args[@]}"
if [[ -z $had_crds && -n $had_operator ]]; then
  kubectl -n kube-system rollout restart deployment/cilium-operator
  kubectl -n kube-system rollout status deployment/cilium-operator --timeout=600s
fi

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

# pods resolve *.localhost to the gateway, so they use the same address as the browser
if [[ $profile != ci ]]; then
  stage cluster DNS
  corefile() { kubectl -n kube-system get configmap coredns -o jsonpath='{.data.Corefile}'; }
  before=$(corefile)
  kubectl apply --server-side --force-conflicts -f "$repo/platform/network/ingress/files/coredns.yaml" >/dev/null
  if [[ $(corefile) != "$before" ]]; then
    kubectl -n kube-system rollout restart deployment/coredns
    kubectl -n kube-system rollout status deployment/coredns --timeout=600s
  fi
fi

stage storage
install_chart local-path "$repo/platform/data/storage/local"
kubectl apply -f "$repo/platform/data/storage/local/network-policy.yaml"
kubectl -n local-path-storage rollout status deployment/local-path-provisioner --timeout=600s

if [[ $profile != ci ]]; then
  stage model image
  publish_model_image
  if [[ $profile == local ]]; then
    stage chat demo images
    "$repo/scripts/local/chat-images.sh" publish
  fi
  stage Agent Router secrets
  agent_router_seeds
  stage platform secrets
  platform_secrets

  stage Argo CD
  CHART_NAMESPACE=argocd install_chart argocd "$repo/platform/delivery/argocd" -f "$cache_dir/charts/argocd/values-local.yaml"
  kubectl -n argocd apply -f "$repo/platform/delivery/argocd/network-policy.yaml" >/dev/null

  stage applications
  [[ -z $(git -C "$repo" status --porcelain) ]] || echo "uncommitted changes are not deployed: Argo CD reads the last commit" >&2
  "$repo/scripts/local/git.sh" push HEAD main
  # AIP_ROOT=0 leaves the applications to be applied by hand, one at a time
  if [[ ${AIP_ROOT:-1} == 1 ]]; then
    kubectl apply -f "$repo/clusters/$profile/root.yaml" >/dev/null
    kubectl -n argocd annotate applications --all argocd.argoproj.io/refresh=normal --overwrite >/dev/null

    # OpenBao comes from Argo CD, so the script waits for it.
    stage initial passwords
    PROFILE=$profile AIP_CLUSTER=$cluster AIP_DIR=$dir "$repo/scripts/local/bootstrap-secrets.sh" generate
    stage Keycloak realm
    PROFILE=$profile AIP_CLUSTER=$cluster AIP_DIR=$dir "$repo/scripts/local/realm.sh"
    if [[ $profile == local ]]; then
      stage chat secrets
      PROFILE=$profile AIP_CLUSTER=$cluster AIP_DIR=$dir "$repo/scripts/local/chat-secrets.sh"
    fi
    stage addresses and test accounts
    PROFILE=$profile AIP_CLUSTER=$cluster AIP_DIR=$dir "$repo/scripts/local/bootstrap-secrets.sh" summary
  fi
fi

stage finished
echo "KUBECONFIG=$KUBECONFIG"
