#!/usr/bin/env bash
# Without arguments checks manifests without a cluster; AIP_LIVE=1 adds drift checks on the live local cluster.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/../.."

fail() {
  echo "FAIL: $*" >&2
  exit 1
}

python3 -c 'import yaml' 2>/dev/null || fail "PyYAML is missing, run make test-drift"

apps=clusters/local/apps
root=clusters/local/root.yaml
argocd=platform/delivery/argocd
for file in "$root" "$argocd/values-local.yaml" "$argocd/waves.md" "$apps"/{prometheus,keda,ingress,agent-router,local-chat,local-simulator,example,gateway,kyverno,postgres,external-secrets,openbao,loki,grafana,gateway-admission}.yaml clusters/{local-lite,ci,prod}/apps/{kyverno,gateway-admission}.yaml; do
  [[ -f "$file" ]] || fail "$file: file is missing"
done

mkdir -p .local
work="$(mktemp -d "$PWD/.local/drift-test.XXXXXX")"
trap 'rm -rf "$work"' EXIT
export HELM_CACHE_HOME=$work/helm/cache HELM_CONFIG_HOME=$work/helm/config HELM_DATA_HOME=$work/helm/data

kube="$(sed -n 's/^kubernetes_version=//p' scripts/local/up.sh)"
subnet="$(sed -n 's/^subnet=//p' scripts/local/up.sh)"
grep -q 'subnet%.0/24}.231' scripts/local/git.sh || fail "scripts/local/git.sh: the Git storage address changed"
git_ip="${subnet%.0/24}.231"

# The copy keeps the relative files/ links to observability/.
cp -R apps platform policies serving observability "$work/"
find "$work/platform" -type d -name charts -prune -exec rm -rf {} +
mkdir "$work/out" "$work/schemas"

render() { # release chart namespace helm-arguments...
  local release=$1 chart=$work/$2 namespace=$3
  if grep -q '^dependencies:' "$chart/Chart.yaml" && [[ ! -d $chart/charts ]]; then
    while read -r url; do
      # OCI dependencies need no repository entry
      [[ $url != oci://* ]] || continue
      helm repo add "$(sha256sum <<<"$url" | cut -c1-12)" "$url" --force-update >/dev/null
    done < <(awk '/repository:/ {print $2}' "$chart/Chart.yaml")
    helm dependency build "$chart" >/dev/null
  fi
  helm template "$release" "$chart" --namespace "$namespace" --kube-version "$kube" --include-crds "${@:4}"
}

# Argo CD with the default values and in local.
render argocd "$argocd" argocd >"$work/argocd-default.yaml"
render argocd "$argocd" argocd -f "$work/$argocd/values-local.yaml" >"$work/out/argocd.yaml"

# Applications are rendered with the same chart, values, release and namespace as in Argo CD.
python3 - "$apps" >"$work/plan" <<'PY'
import json, pathlib, sys, yaml

for path in sorted(pathlib.Path(sys.argv[1]).glob("*.yaml")):
    app = yaml.safe_load(path.read_text(encoding="utf-8"))
    source = app["spec"]["source"]
    if "helm" not in source and source["path"].startswith("policies/"):
        print(json.dumps([path.stem, source["path"], None, [], None]))
        continue
    helm = source.get("helm", {})
    print(json.dumps([helm.get("releaseName", app["metadata"]["name"]), source["path"],
                      app["spec"]["destination"]["namespace"], helm.get("valueFiles", []),
                      helm.get("valuesObject")]))
PY
while IFS= read -r line; do
  release=$(jq -r '.[0]' <<<"$line")
  chart=$(jq -r '.[1]' <<<"$line")
  namespace=$(jq -r '.[2]' <<<"$line")
  # A directory of policies is applied as it is; Argo CD does not read its subdirectories.
  if [[ $namespace == null ]]; then
    files=("$work/$chart"/*.yaml)
    [[ -f ${files[0]} ]] || fail "$release: no manifests in $chart"
    # -s: append the separator after every file, not only after the last one
    sed -s -e '$a---' "${files[@]}" >"$work/out/$release.yaml"
    continue
  fi
  [[ -f $work/$chart/Chart.yaml ]] || fail "$release: chart $chart is missing"
  args=()
  while read -r file; do args+=(-f "$work/$chart/$file"); done < <(jq -r '.[3][]' <<<"$line")
  jq '.[4] // {}' <<<"$line" >"$work/values-$release.json"
  render "$release" "$chart" "$namespace" "${args[@]}" -f "$work/values-$release.json" >"$work/out/$release.yaml"
done <"$work/plan"

python3 - "$work" "$apps" "$root" "$argocd/waves.md" "git://$git_ip/ai-platform.git" "$git_ip" <<'PY'
import json, pathlib, re, sys, yaml

work, apps_dir, root_file, waves_file, repo_url, git_ip = sys.argv[1:]
work = pathlib.Path(work)
errors = []


def check(ok, message):
    if not ok:
        errors.append(message)


def documents(path):
    return [d for d in yaml.safe_load_all(pathlib.Path(path).read_text(encoding="utf-8")) if d]


apps = {}
for path in sorted(pathlib.Path(apps_dir).glob("*.yaml")):
    (app,) = documents(path)
    check(app["metadata"]["name"] == path.stem, f"{path}: the name does not match the file")
    apps[path.stem] = app

(root,) = documents(root_file)
check(root["spec"]["source"]["path"] == apps_dir, "root: the path does not point to apps/")
check(root["spec"].get("syncPolicy", {}).get("retry", {}).get("limit", 0) > 5, "root: without retries a failed wave stops the next ones")
for name, app in [("root", root), *apps.items()]:
    spec = app["spec"]
    check(app["kind"] == "Application" and app["metadata"]["namespace"] == "argocd", f"{name}: not an Application in argocd")
    check(spec["source"]["repoURL"] == repo_url, f"{name}: repoURL is not {repo_url}")
    check(spec["source"]["targetRevision"] == "main", f"{name}: targetRevision is not main")
    check(spec.get("syncPolicy", {}).get("automated") == {"prune": True, "selfHeal": True}, f"{name}: prune and selfHeal are missing")

# Manifest waves match the table in waves.md.
table = {}
for wave, names in re.findall(r"^\| (\d+) \| ([^|]+) \|", pathlib.Path(waves_file).read_text(encoding="utf-8"), re.M):
    table.update({n: wave for n in re.findall(r"`([^`]+)`", names)})
waves = {n: a["metadata"].get("annotations", {}).get("argocd.argoproj.io/sync-wave") for n, a in apps.items()}
check(waves == table, f"waves {waves} do not match waves.md {table}")
if None not in waves.values():
    order = {n: int(w) for n, w in waves.items()}
    check(order["prometheus"] < order["keda"] < order["local-simulator"], f"wave order: {order}")
    check(order["local-simulator"] < order["gateway"] > order["agent-router"] > order["ingress"], f"wave order: {order}")

# spec.replicas is ignored only where autoscaling owns the replicas.
autoscaled = set()
for name, app in apps.items():
    rendered = documents(work / "out" / f"{name}.yaml")
    if any(d["kind"] in ("HorizontalPodAutoscaler", "ScaledObject") for d in rendered):
        autoscaled.add(name)
for name, app in apps.items():
    ignored = [i for i in app["spec"].get("ignoreDifferences", []) if "/spec/replicas" in i.get("jsonPointers", [])]
    respected = "RespectIgnoreDifferences=true" in app["spec"].get("syncPolicy", {}).get("syncOptions", [])
    check(bool(ignored) == (name in autoscaled), f"{name}: ignoreDifferences on spec.replicas is allowed only with autoscaling")
    check(not ignored or respected, f"{name}: without RespectIgnoreDifferences a sync resets the replicas")

# In local repo-server reaches the Git storage; the default render has no such egress.
def git_egress(path):
    return [
        d["metadata"]["name"]
        for d in documents(path)
        if d["kind"] == "NetworkPolicy"
        and d["spec"]["podSelector"]["matchLabels"].get("app.kubernetes.io/name") == "argocd-repo-server"
        and any(
            rule.get("to") == [{"ipBlock": {"cidr": f"{git_ip}/32"}}] and rule.get("ports") == [{"protocol": "TCP", "port": 9418}]
            for rule in d["spec"].get("egress", [])
        )
    ]


check(git_egress(work / "out" / "argocd.yaml"), "argocd local: repo-server has no egress to the Git storage")
check(not git_egress(work / "argocd-default.yaml"), "argocd: the Git storage egress leaked into the default render")

argocd = documents(work / "out" / "argocd.yaml")
(config,) = [d for d in argocd if d["kind"] == "ConfigMap" and d["metadata"]["name"] == "argocd-cm"]
check("resource.customizations.health.argoproj.io_Application" in config["data"], "argocd-cm: waves between applications do not wait for health")


# Application schema from the CRD of the pinned chart; unknown fields are rejected.
def strict(node):
    if isinstance(node, dict):
        if "properties" in node and not node.get("x-kubernetes-preserve-unknown-fields"):
            node.setdefault("additionalProperties", False)
        for value in node.values():
            strict(value)


(crd,) = [d for d in argocd if d["kind"] == "CustomResourceDefinition" and d["spec"]["names"]["kind"] == "Application"]
schema = crd["spec"]["versions"][0]["schema"]["openAPIV3Schema"]
strict(schema)
schema["properties"]["metadata"] = {"type": "object"}
(work / "schemas" / "application_v1alpha1.json").write_text(json.dumps(schema), encoding="utf-8")

# The admission rule names the account that applies the gateway, so both must follow the charts.
(controller,) = [
    d for d in argocd if d["kind"] == "StatefulSet" and d["metadata"]["name"] == "argocd-application-controller"
]
account = f"system:serviceaccount:argocd:{controller['spec']['template']['spec']['serviceAccountName']}"
check(config["data"].get("application.sync.impersonation.enabled") == "false", "argocd-cm: sync impersonation changes the requester")
namespace = apps["gateway"]["spec"]["destination"]["namespace"]
for name in ("restrict-lua", "restrict-envoyproxy"):
    (rule,) = documents(f"policies/gateway/{name}.yaml")
    expressions = " ".join(v["expression"] for v in rule["spec"]["validations"])
    check(f"'{account}'" in expressions, f"{name}: the requester is not {account}")
    check(f"'{namespace}'" in expressions, f"{name}: the namespace is not {namespace}")
    # The CLI cannot give a different oldObject, so the equality of the update exception is pinned as text.
    unchanged = "(request.operation == 'UPDATE' && object.?spec == oldObject.?spec)"
    check(unchanged in " ".join(expressions.split()), f"{name}: an update is allowed only with an unchanged spec")

# Every profile installs the controller and the rule; a directory source applies the rule.
for profile in ("local", "local-lite", "ci", "prod"):
    for name, path in (("kyverno", "platform/security/kyverno"), ("gateway-admission", "policies/gateway")):
        file = pathlib.Path(f"clusters/{profile}/apps/{name}.yaml")
        (app,) = documents(file)
        spec = app["spec"]
        check(app["metadata"]["name"] == name and app["metadata"]["namespace"] == "argocd", f"{file}: name or namespace")
        check(spec["source"]["path"] == path and spec["source"]["targetRevision"] == "main", f"{file}: source")
        check(spec.get("syncPolicy", {}).get("automated") == {"prune": True, "selfHeal": True}, f"{file}: prune and selfHeal are missing")
    check(int(waves["kyverno"]) < int(waves["gateway-admission"]), "gateway-admission needs the Kyverno CRDs first")

for error in errors:
    print(f"FAIL: {error}", file=sys.stderr)
sys.exit(bool(errors))
PY

kubeconform -strict -summary -kubernetes-version "$kube" -schema-location "$work/schemas/{{.ResourceKind}}_{{.ResourceAPIVersion}}.json" \
  "$root" "$apps"/*.yaml clusters/prod/apps/*.yaml || fail "Application schema"
# Custom resources (CRD, Gateway, Certificate) have no schema here and are skipped.
kubeconform -strict -summary -ignore-missing-schemas -kubernetes-version "$kube" "$work"/out/*.yaml || fail "render schemas"

# local-chat comes from the local registry (policy exception is 002 T023), its tag must follow the Dockerfile.
registry_ip="${subnet%.0/24}.230"
tag=df-$(sha256sum images/local-model/Dockerfile | cut -c1-12)
grep -q "image: $registry_ip:5000/local-model:$tag\$" "$work/out/local-chat.yaml" ||
  fail "local-chat: the image must be $registry_ip:5000/local-model:$tag"

# The chat demo also runs images of the local registry; their tags follow the sources (tests/knowledge/local_profile_test.py).
for app in indexer mcp; do
  if grep -E '^ *image: ' "$work/out/$app.yaml" | grep -vE "image: \"?$registry_ip:5000/(local-model:$tag|(indexer|mcp-servers|demo-data):src-[0-9a-f]{12})\"?$" |
    grep -vE '@sha256:[0-9a-f]{64}"?$'; then
    fail "$app: an image is neither from the local registry nor pinned by digest"
  fi
done

# Every other demo pod passes the image policy.
resources=()
for file in "$work"/out/*.yaml; do
  case ${file##*/} in
    local-chat.yaml | indexer.yaml | mcp.yaml) ;;
    *) resources+=(--resource "$file") ;;
  esac
done
kyverno apply policies/images/public-images.yaml "${resources[@]}" >"$work/policy.log" 2>&1 ||
  fail "image rejected: $(cat "$work/policy.log")"
grep -Eq 'pass: [1-9][0-9]*, fail: 0, warn: 0, error: 0' "$work/policy.log" || fail "image policy: $(cat "$work/policy.log")"

echo "PASS: static delivery checks"

if [[ ${AIP_LIVE:-} != 1 ]]; then
  echo "NOT CHECKED: Synced state, drift revert need AIP_LIVE=1 and a cluster"
  exit 0
fi

[[ -n ${KUBECONFIG:-} ]] || fail "set KUBECONFIG of the local cluster"
[[ $(kubectl config current-context) == *@ai-platform-* ]] || fail "KUBECONFIG does not point to an ai-platform cluster"

until_ok() { # seconds description command...
  local deadline=$((SECONDS + $1)) what=$2
  shift 2
  until "$@"; do
    ((SECONDS < deadline)) || fail "$what"
    sleep 5
  done
}
state() {
  kubectl -n argocd get application "$1" -o jsonpath='{.status.sync.status}/{.status.health.status}' 2>/dev/null
}
is_ready() { [[ $(state "$1") == Synced/Healthy ]]; }
replicas_are() { # namespace deployment count
  [[ $(kubectl -n "$1" get deployment "$2" -o jsonpath='{.spec.replicas}') == "$3" ]]
}

for app in root "$apps"/*.yaml; do
  app=$(basename "$app" .yaml)
  until_ok 900 "$app: not Synced/Healthy, state $(state "$app" || true)" is_ready "$app"
done

# A manual change is reverted within 5 minutes (SC-002).
kubectl -n example scale deployment/example --replicas=3
until_ok 300 "the manual replica change was not reverted" replicas_are example example 1

echo "PASS: drift on the live cluster"
