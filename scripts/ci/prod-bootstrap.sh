#!/usr/bin/env bash
# First installation of prod (002 T008): prod-bootstrap.sh check|apply --kubeconfig FILE [--confirm CONTEXT] [--private-values DIR]
set -euo pipefail

repo=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
cilium=$repo/platform/network/cilium
argocd=$repo/platform/delivery/argocd
root=$repo/clusters/prod/root.yaml
# namespaces whose routes the gateway accepts
gateway_namespaces=(keycloak monitoring)
# created by a person before the run, see the runbook; this script never reads or writes their values
manual_secrets=("openbao openbao-unseal" "ingress acme-dns-token")

die() { echo "prod-bootstrap.sh: $*" >&2; exit 1; }
usage() { die "usage: prod-bootstrap.sh check|apply --kubeconfig FILE [--confirm CONTEXT] [--private-values DIR]"; }

action=${1:-}
[[ $action == check || $action == apply ]] || usage
shift
kubeconfig='' confirm='' private=''
while (($#)); do
  [[ $# -ge 2 ]] || usage
  case $1 in
    --kubeconfig) kubeconfig=$2 ;;
    --confirm) confirm=$2 ;;
    --private-values) private=$2 ;;
    *) usage ;;
  esac
  shift 2
done
# no default: the current context of the person could be another cluster
[[ -n $kubeconfig ]] || usage
[[ -f $kubeconfig ]] || die "no kubeconfig: $kubeconfig"
export KUBECONFIG=$kubeconfig

for tool in kubectl helm curl sha256sum awk; do
  command -v "$tool" >/dev/null || die "$tool is not installed (run through mise exec)"
done
for file in "$cilium/values.yaml" "$cilium/values-prod.yaml" "$cilium/files/gateway-api.sha256" \
  "$argocd/values.yaml" "$argocd/values-prod.yaml" "$root"; do
  [[ -f $file ]] || die "missing file: ${file#"$repo"/}"
done

argocd_values=(-f "$argocd/values.yaml" -f "$argocd/values-prod.yaml")
# a repository with private values needs them for Argo CD itself and its read access before the root application
if [[ -d $repo/clusters/prod/private-example ]]; then
  ! grep -rq 'git\.example\.invalid' "$repo/clusters/prod/apps" ||
    die "clusters/prod/apps still names git.example.invalid (docs/runbooks/private-values.md)"
  [[ -n $private ]] || die "--private-values DIR is required (docs/runbooks/private-values.md)"
  [[ -f $private/clusters/prod/argocd.yaml ]] || die "missing file: $private/clusters/prod/argocd.yaml"
  argocd_values+=(-f "$private/clusters/prod/argocd.yaml")
  manual_secrets+=("argocd ai-platform-config")
fi

context=$(kubectl config current-context) || die "the kubeconfig has no current context"
kubectl get --raw /readyz >/dev/null || die "the API server of $context is not ready"
for entry in "${manual_secrets[@]}"; do
  read -r namespace name <<<"$entry"
  kubectl -n "$namespace" get secret "$name" -o name >/dev/null 2>&1 ||
    die "Secret $name is missing in namespace $namespace; create it as in docs/runbooks/prod-bootstrap.md"
done

if [[ $action == check ]]; then
  echo "prod-bootstrap.sh: preconditions are met for $context; nothing was changed"
  exit 0
fi
[[ $confirm == "$context" ]] || die "to change this cluster pass --confirm $context"

temporary=$(mktemp -d)
trap 'rm -rf "${temporary:?}"' EXIT
export HELM_CACHE_HOME=$temporary/helm/cache HELM_CONFIG_HOME=$temporary/helm/config HELM_DATA_HOME=$temporary/helm/data

# charts are built in a copy, so the checkout stays clean
build_chart() { # directory name
  local url index=0
  cp -R "$1" "$temporary/$2"
  while read -r url; do
    index=$((index + 1))
    [[ $url == oci://* ]] || helm repo add "$2-$index" "$url" --force-update >/dev/null
  done < <(awk '/repository:/ {print $2}' "$temporary/$2/Chart.yaml")
  helm dependency build "$temporary/$2" >/dev/null
}

echo "== Gateway API CRDs"
mkdir "$temporary/crds"
while read -r sum url; do
  file=$temporary/crds/${url##*/}
  curl -fsSL "$url" -o "$file"
  echo "$sum  $file" | sha256sum --check --quiet >/dev/null 2>&1 || die "wrong checksum: $url"
done <"$cilium/files/gateway-api.sha256"
# all files are checked before the first change
build_chart "$cilium" cilium
build_chart "$argocd" argocd
kubectl apply --server-side -f "$temporary/crds"

echo "== Cilium"
helm upgrade --install cilium "$temporary/cilium" --namespace kube-system \
  -f "$cilium/values.yaml" -f "$cilium/values-prod.yaml" --wait --timeout 15m
kubectl wait --for=condition=Ready nodes --all --timeout 10m

echo "== Namespaces behind the gateway"
for namespace in "${gateway_namespaces[@]}"; do
  kubectl create namespace "$namespace" --dry-run=client -o yaml | kubectl apply -f -
  kubectl label namespace "$namespace" ai-platform/gateway-access=true --overwrite
done

echo "== Argo CD"
helm upgrade --install argocd "$temporary/argocd" --namespace argocd --create-namespace \
  "${argocd_values[@]}" --wait --timeout 15m

echo "== Root application"
kubectl apply -f "$root"

echo "prod-bootstrap.sh: done; enter the values of docs/secrets.md in OpenBao once it is healthy"
