#!/usr/bin/env bash
# Без аргументів перевіряє маніфести без кластера; AIP_LIVE=1 додає перевірку розбіжностей на живому local.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/../.."

fail() {
  echo "FAIL: $*" >&2
  exit 1
}

apps=clusters/local/apps
root=clusters/local/root.yaml
argocd=platform/delivery/argocd
for file in "$root" "$argocd/values-local.yaml" "$argocd/waves.md" "$apps"/{prometheus,keda,demo-chat,example,ingress}.yaml; do
  [[ -f "$file" ]] || fail "$file: немає файлу"
done

mkdir -p .local
work="$(mktemp -d "$PWD/.local/drift-test.XXXXXX")"
trap 'rm -rf "$work"' EXIT
export HELM_CACHE_HOME=$work/helm/cache HELM_CONFIG_HOME=$work/helm/config HELM_DATA_HOME=$work/helm/data

kube="$(sed -n 's/^kubernetes_version=//p' scripts/local/up.sh)"
subnet="$(sed -n 's/^subnet=//p' scripts/local/up.sh)"
grep -q 'subnet%.0/24}.231' scripts/local/git.sh || fail "scripts/local/git.sh: змінилася адреса Git-сховища"
git_ip="${subnet%.0/24}.231"

# Копія зберігає відносні посилання files/ на observability/.
cp -R platform serving observability "$work/"
find "$work/platform" -type d -name charts -prune -exec rm -rf {} +
mkdir "$work/out" "$work/schemas"

render() { # release chart namespace helm-arguments...
  local release=$1 chart=$work/$2 namespace=$3
  if grep -q '^dependencies:' "$chart/Chart.yaml" && [[ ! -d $chart/charts ]]; then
    while read -r url; do
      helm repo add "$(sha256sum <<<"$url" | cut -c1-12)" "$url" --force-update >/dev/null
    done < <(awk '/repository:/ {print $2}' "$chart/Chart.yaml")
    helm dependency build "$chart" >/dev/null
  fi
  helm template "$release" "$chart" --namespace "$namespace" --kube-version "$kube" --include-crds "${@:4}"
}

# Argo CD у типовій конфігурації та в local.
render argocd "$argocd" argocd >"$work/argocd-default.yaml"
render argocd "$argocd" argocd -f "$work/$argocd/values-local.yaml" >"$work/out/argocd.yaml"

# Застосунки рендеряться з тими самими чартом, значеннями, релізом і простором, що й в Argo CD.
python3 - "$apps" >"$work/plan" <<'PY'
import json, pathlib, sys, yaml

for path in sorted(pathlib.Path(sys.argv[1]).glob("*.yaml")):
    app = yaml.safe_load(path.read_text(encoding="utf-8"))
    source = app["spec"]["source"]
    helm = source.get("helm", {})
    print(json.dumps([helm.get("releaseName", app["metadata"]["name"]), source["path"],
                      app["spec"]["destination"]["namespace"], helm.get("valueFiles", []),
                      helm.get("valuesObject")]))
PY
while IFS= read -r line; do
  release=$(jq -r '.[0]' <<<"$line")
  chart=$(jq -r '.[1]' <<<"$line")
  namespace=$(jq -r '.[2]' <<<"$line")
  [[ -f $work/$chart/Chart.yaml ]] || fail "$release: немає чарта $chart"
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
    check(app["metadata"]["name"] == path.stem, f"{path}: назва не збігається з файлом")
    apps[path.stem] = app

(root,) = documents(root_file)
check(root["spec"]["source"]["path"] == apps_dir, "root: шлях не вказує на apps/")
check(root["spec"].get("syncPolicy", {}).get("retry", {}).get("limit", 0) > 5, "root: без повторів невдала хвиля зупиняє наступні")
for name, app in [("root", root), *apps.items()]:
    spec = app["spec"]
    check(app["kind"] == "Application" and app["metadata"]["namespace"] == "argocd", f"{name}: не Application в argocd")
    check(spec["source"]["repoURL"] == repo_url, f"{name}: repoURL не {repo_url}")
    check(spec["source"]["targetRevision"] == "main", f"{name}: targetRevision не main")
    check(spec.get("syncPolicy", {}).get("automated") == {"prune": True, "selfHeal": True}, f"{name}: немає prune і selfHeal")

# Хвилі в маніфестах збігаються з таблицею waves.md.
table = {}
for wave, names in re.findall(r"^\| (\d+) \| ([^|]+) \|", pathlib.Path(waves_file).read_text(encoding="utf-8"), re.M):
    table.update({n: wave for n in re.findall(r"`([^`]+)`", names)})
waves = {n: a["metadata"].get("annotations", {}).get("argocd.argoproj.io/sync-wave") for n, a in apps.items()}
check(waves == table, f"хвилі {waves} не збігаються з waves.md {table}")
if None not in waves.values():
    order = {n: int(w) for n, w in waves.items()}
    check(order["prometheus"] < order["keda"] < order["demo-chat"] <= order["ingress"], f"порядок хвиль: {order}")

# spec.replicas ігнорується лише там, де репліками керує автомасштабування.
autoscaled = {"demo-chat"}
for name, app in apps.items():
    rendered = documents(work / "out" / f"{name}.yaml")
    if any(d["kind"] in ("HorizontalPodAutoscaler", "ScaledObject") for d in rendered):
        autoscaled.add(name)
for name, app in apps.items():
    ignored = [i for i in app["spec"].get("ignoreDifferences", []) if "/spec/replicas" in i.get("jsonPointers", [])]
    respected = "RespectIgnoreDifferences=true" in app["spec"].get("syncPolicy", {}).get("syncOptions", [])
    check(bool(ignored) == (name in autoscaled), f"{name}: ignoreDifferences на spec.replicas має бути лише з автомасштабуванням")
    check(not ignored or respected, f"{name}: без RespectIgnoreDifferences синхронізація скине репліки")

# Repo-server у local дістається Git-сховища, типовий рендер цього напрямку не має.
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


check(git_egress(work / "out" / "argocd.yaml"), "argocd local: repo-server не має egress до Git-сховища")
check(not git_egress(work / "argocd-default.yaml"), "argocd: напрямок до Git-сховища потрапив у типовий рендер")

argocd = documents(work / "out" / "argocd.yaml")
(config,) = [d for d in argocd if d["kind"] == "ConfigMap" and d["metadata"]["name"] == "argocd-cm"]
check("resource.customizations.health.argoproj.io_Application" in config["data"], "argocd-cm: хвилі між застосунками не чекають здоров'я")


# Схема Application із CRD закріпленого чарта; невідомі поля заборонені.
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

for error in errors:
    print(f"FAIL: {error}", file=sys.stderr)
sys.exit(bool(errors))
PY

kubeconform -strict -summary -kubernetes-version "$kube" -schema-location "$work/schemas/{{.ResourceKind}}_{{.ResourceAPIVersion}}.json" \
  "$root" "$apps"/*.yaml || fail "схема Application"
# Власні ресурси (CRD, Gateway, Certificate) тут без схем і пропускаються.
kubeconform -strict -summary -ignore-missing-schemas -kubernetes-version "$kube" "$work"/out/*.yaml || fail "схеми рендеру"

# Усі поди демо проходять політику образів.
resources=()
for file in "$work"/out/*.yaml; do resources+=(--resource "$file"); done
kyverno apply policies/images/public-images.yaml "${resources[@]}" >"$work/policy.log" 2>&1 ||
  fail "образ відхилено: $(cat "$work/policy.log")"
grep -Eq 'pass: [1-9][0-9]*, fail: 0, warn: 0, error: 0' "$work/policy.log" || fail "політика образів: $(cat "$work/policy.log")"

echo "PASS: статичні перевірки доставки"

if [[ ${AIP_LIVE:-} != 1 ]]; then
  echo "НЕ ПЕРЕВІРЕНО: стан Synced, повернення ручної зміни й HPA потребують AIP_LIVE=1 і кластера"
  exit 0
fi

[[ -n ${KUBECONFIG:-} ]] || fail "задайте KUBECONFIG кластера local"
[[ $(kubectl config current-context) == *@ai-platform-* ]] || fail "KUBECONFIG веде не в кластер ai-platform"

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
  until_ok 900 "$app: не Synced/Healthy, стан $(state "$app" || true)" is_ready "$app"
done

# Ручна зміна повертається до 5 хвилин (SC-002).
kubectl -n example scale deployment/example --replicas=3
until_ok 300 "ручна зміна реплік не повернулася" replicas_are example example 1

# HPA з minReplicas 2 масштабує й без metrics-server.
cleanup_hpa() {
  kubectl -n models delete horizontalpodautoscaler drift-test --ignore-not-found >/dev/null
  kubectl -n models scale deployment/demo-chat --replicas=1 >/dev/null
  rm -rf "$work"
}
trap cleanup_hpa EXIT
kubectl -n models autoscale deployment/demo-chat --name=drift-test --min=2 --max=2
until_ok 120 "HPA не змінив кількість реплік" replicas_are models demo-chat 2
kubectl -n argocd annotate application demo-chat argocd.argoproj.io/refresh=hard --overwrite
sleep 60
replicas_are models demo-chat 2 || fail "Argo CD скинув репліки, задані HPA"
[[ $(state demo-chat) == Synced/* ]] || fail "репліки від HPA вважаються розбіжністю: $(state demo-chat)"

echo "PASS: розбіжності на живому кластері"
