#!/usr/bin/env bash
# Delivers the checked commit to the ci cluster: deploy.sh plan|apply --sha SHA [--base SHA] [--images DIR] [--out DIR]
set -euo pipefail

repo=${AIP_REPO:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)}
export PROFILE=ci
cluster=${AIP_CLUSTER:-ai-platform-ci}
export KUBECONFIG=${KUBECONFIG:-$repo/.local/$cluster/kubeconfig}
argocd=$repo/platform/delivery/argocd
wait_seconds=${AIP_WAIT_SECONDS:-600}

die() { echo "deploy.sh: $*" >&2; exit 1; }
usage() { die "usage: deploy.sh plan|apply --sha SHA [--base SHA] [--images DIR] [--out DIR (plan)]"; }

action=${1:-}
[[ $action == plan || $action == apply ]] || usage
shift
sha='' base='' images='' out=''
while (($#)); do
  [[ $# -ge 2 ]] || usage
  case $1 in
    --sha) sha=$2 ;;
    --base) base=$2 ;;
    --images) images=$2 ;;
    --out) out=$2 ;;
    *) usage ;;
  esac
  shift 2
done
[[ $sha =~ ^[0-9a-f]{40}$ ]] || die "--sha must be a full commit id"
[[ $action != plan || -n $out ]] || usage
# the manifests are read from the working tree, so it has to be the checked commit
[[ $(git -C "$repo" rev-parse HEAD) == "$sha" ]] || die "the checkout is not at $sha"

temporary=$(mktemp -d)
trap 'rm -rf "${temporary:?}"' EXIT
python=${AIP_PYTHON:-}
if [[ -z $python ]]; then
  python3 -m venv "$repo/.local/venv-deploy"
  "$repo/.local/venv-deploy/bin/pip" install -q --require-hashes -r "$repo/scripts/ci/requirements.txt"
  python=$repo/.local/venv-deploy/bin/python
fi
[[ $action == plan ]] || out=$temporary/plan

# an unknown base (first push, force push) deploys everything
if [[ -n $base ]] && git -C "$repo" cat-file -e "$base^{commit}" 2>/dev/null; then
  git -C "$repo" diff --name-only --no-renames "$base...$sha" >"$temporary/changed"
  everything=0
else
  : >"$temporary/changed"
  everything=1
fi
has_images=0
[[ -z $images || ! -s $images/images.txt ]] || has_images=1

"$python" -B - "$repo" "$sha" "$temporary/changed" "$everything" "$has_images" "$out" <<'PY'
import os, pathlib, sys, yaml

repo, sha, changed_file, everything, has_images, out = sys.argv[1:]
repo, out = pathlib.Path(repo).resolve(), pathlib.Path(out)
changed = set(pathlib.Path(changed_file).read_text(encoding="utf-8").split("\n")) - {""}
# What an application needs in the cluster before it can become healthy.
NEEDS = {
    "agent-router": ["ingress"],
    "local-simulator": ["prometheus", "keda"],
    "gateway": ["agent-router", "local-simulator"],
    "external-secrets": ["postgres"],
    "openbao": ["external-secrets"],
    "grafana": ["prometheus"],
    "gateway-admission": ["kyverno"],
}
# A change of the delivery or of what builds the ci cluster can break any application.
DELIVERY = (
    "platform/delivery/argocd/", "clusters/ci/root.yaml", "scripts/ci/deploy.sh", "scripts/ci/image.sh",
    "platform/network/cilium/", "platform/data/storage/local/", "talos/ci/", ".github/workflows/cluster-ci.yml",
    "scripts/local/up.sh", "scripts/local/git.sh", "scripts/local/registry.sh", "scripts/local/keys.sh",
)


def under(path, prefix):
    return path == prefix or path.startswith(prefix.rstrip("/") + "/")


def inputs(path, app):
    """Files and directories that decide what the application installs, links included."""
    source = app["spec"]["source"]
    chart = repo / source["path"]
    found = [path, chart]
    found += [chart / values for values in source.get("helm", {}).get("valueFiles", [])]
    found += [p for p in chart.rglob("*") if p.is_symlink()]
    return {os.path.relpath(os.path.realpath(p), repo) for p in found} | {os.path.relpath(p, repo) for p in found}


apps = {}
for path in sorted((repo / "clusters" / "ci" / "apps").glob("*.yaml")):
    apps[path.stem] = (path, yaml.safe_load(path.read_text(encoding="utf-8")))

if everything == "1" or any(under(c, d) for c in changed for d in DELIVERY):
    selected = set(apps)
else:
    selected = {
        name for name, (path, app) in apps.items()
        if any(under(c, i) for c in changed for i in inputs(path, app))
    }
    if has_images == "1" or any(under(c, "policies/images") or c == "clusters/ci/image-policies.yaml" for c in changed):
        selected.add("kyverno")

queue = list(selected)
while queue:
    for needed in NEEDS.get(queue.pop(), []):
        if needed not in selected:
            selected.add(needed)
            queue.append(needed)

(out / "apps").mkdir(parents=True, exist_ok=True)
ordered = sorted(selected, key=lambda n: (int(apps[n][1]["metadata"]["annotations"]["argocd.argoproj.io/sync-wave"]), n))
for name in ordered:
    app = apps[name][1]
    app["spec"]["source"]["targetRevision"] = sha
    (out / "apps" / f"{name}.yaml").write_text(yaml.safe_dump(app, sort_keys=False), encoding="utf-8")
waves = [f'{apps[n][1]["metadata"]["annotations"]["argocd.argoproj.io/sync-wave"]} {n}' for n in ordered]
(out / "waves").write_text("".join(f"{w}\n" for w in waves), encoding="utf-8")
(out / "selected").write_text("".join(f"{n}\n" for n in ordered), encoding="utf-8")
PY

echo "deploy.sh: applications for $sha: $(tr '\n' ' ' <"$out/selected")"
[[ $action == apply ]] || exit 0
[[ -s $out/selected ]] || exit 0

for tool in kubectl helm git; do
  command -v "$tool" >/dev/null || die "$tool is not installed (run through mise exec)"
done

# Argo CD reads the commit from the Git storage next to the cluster, so a fork needs no access to GitHub
"$repo/scripts/local/git.sh" start
"$repo/scripts/local/git.sh" push "$sha" checked
"$repo/scripts/local/up.sh" secrets

export HELM_CACHE_HOME=$temporary/helm/cache HELM_CONFIG_HOME=$temporary/helm/config HELM_DATA_HOME=$temporary/helm/data
cp -R "$argocd" "$temporary/argocd"
rm -f "$temporary/argocd/network-policy.yaml"
while read -r url; do
  helm repo add argocd "$url" --force-update >/dev/null
done < <(awk '/repository:/ {print $2}' "$temporary/argocd/Chart.yaml")
helm dependency build "$temporary/argocd" >/dev/null
helm upgrade --install argocd "$temporary/argocd" -n argocd --create-namespace -f "$temporary/argocd/values-local.yaml" --wait --timeout 15m >/dev/null
kubectl -n argocd apply -f "$argocd/network-policy.yaml"

# ci has no load balancer, so the Gateway never gets an address and these two stay Progressing
no_address=' ingress gateway '
ready() { # application
  local state
  state=$(kubectl -n argocd get application "$1" -o jsonpath='{.status.sync.status}/{.status.health.status}/{.status.sync.revision}' 2>/dev/null) || return 1
  [[ $state == "Synced/Healthy/$sha" ]] || { [[ $no_address == *" $1 "* && $state == "Synced/Progressing/$sha" ]]; }
}

apply_policies() {
  local key=-
  [[ -z $images || ! -f $images/signer.pub ]] || key=$images/signer.pub
  "$python" -B - "$repo" "$key" <<'PY' | kubectl apply --server-side --force-conflicts -f -
import pathlib, sys, yaml

repo, key = pathlib.Path(sys.argv[1]), sys.argv[2]
policies = {}
for path in [*sorted((repo / "policies" / "images").glob("*.yaml")), repo / "clusters" / "ci" / "image-policies.yaml"]:
    for doc in yaml.safe_load_all(path.read_text(encoding="utf-8")):
        policies[doc["metadata"]["name"]] = doc
if key != "-":
    for attestor in policies["ci-images"]["spec"]["attestors"]:
        attestor["cosign"]["key"]["data"] = pathlib.Path(key).read_text(encoding="utf-8")
print(yaml.safe_dump_all(policies.values()))
PY
}

waves=$(cut -d' ' -f1 "$out/waves" | uniq)
for wave in $waves; do
  names=$(awk -v wave="$wave" '$1 == wave {print $2}' "$out/waves")
  for name in $names; do
    kubectl apply -f "$out/apps/$name.yaml"
  done
  for name in $names; do
    deadline=$((SECONDS + wait_seconds))
    until ready "$name"; do
      ((SECONDS < deadline)) || die "$name is not Synced and Healthy at $sha after $wait_seconds seconds"
      sleep 1
    done
  done
  [[ " $(tr '\n' ' ' <<<"$names") " != *" kyverno "* ]] || apply_policies
done

# the webhook verifies the signature of every built image; nothing is created
if [[ -n $images && -s $images/images.txt ]]; then
  while read -r name reference; do
    printf 'apiVersion: v1\nkind: Pod\nmetadata:\n  name: probe-%s\n  namespace: default\nspec:\n  containers:\n    - name: probe\n      image: %s\n' \
      "${name//[._]/-}" "$reference" | kubectl create --dry-run=server -f - ||
      die "the cluster rejects the signed image $reference"
  done <"$images/images.txt"
fi
echo "deploy.sh: $sha is delivered"
