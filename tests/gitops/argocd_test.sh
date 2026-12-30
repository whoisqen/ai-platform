#!/usr/bin/env bash
# Перевіряє чарт Argo CD без кластера; архів чарта завантажується з репозиторію argo-helm.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/../.."

fail() {
  echo "FAIL: $*" >&2
  exit 1
}

chart=platform/delivery/argocd
for file in "$chart"/{Chart.yaml,Chart.lock,values.yaml,network-policy.yaml,README.md,templates/network-policy.yaml}; do
  [[ -f "$file" ]] || fail "$file: немає файлу сервісу"
done

version=10.20.14
sha256=7968492da54e6185dfcdb87d51b15cea29b8a07025e263111d20bc77a2e5fb43
repo=https://argoproj.github.io/argo-helm
for file in Chart.yaml Chart.lock; do
  grep -Eq "^ *(- )?version: $version\$" "$chart/$file" || fail "$file: версія чарта не $version"
done

# Argo CD 3.6 тестується на Kubernetes 1.34-1.37.
kube="$(sed -n 's/^kubernetes_version=//p' scripts/local/up.sh)"
[[ "$kube" =~ ^1\.3[4-7]\. ]] || fail "Kubernetes $kube не підтримується обраною версією Argo CD"

mkdir -p .local
work="$(mktemp -d "$PWD/.local/argocd-test.XXXXXX")"
trap 'rm -rf "$work"' EXIT
cp -R "$chart" "$work/chart"
rm -rf "$work/chart/charts"
mkdir "$work/chart/charts" "$work/docs"
helm pull argo-cd --repo "$repo" --version "$version" --destination "$work/chart/charts" >/dev/null
echo "$sha256  $work/chart/charts/argo-cd-$version.tgz" | sha256sum --check --quiet || fail "архів чарта змінився"

out="$work/rendered.yaml"
helm template argocd "$work/chart" --namespace argocd --include-crds --kube-version "$kube" >"$out"

# Кожен документ рендеру в окремому файлі.
awk -v dir="$work/docs" '/^---/ { n++; next } { print > (dir "/" n+0) }' "$out"
docs() {
  grep -lxE "kind: ($1)" "$work"/docs/* || true
}
count() {
  grep -cE -- "$1" "$2" || true
}
doc_name() {
  sed -n '/^metadata:/,/^[a-z]*:$/s/^  name: //p' "$1" | head -1 | tr -d '"'
}

mapfile -t workloads < <(docs 'Deployment|StatefulSet|DaemonSet|Job|CronJob')
names="$(for doc in "${workloads[@]}"; do doc_name "$doc"; done | sort | tr '\n' ' ')"
expected="argocd-application-controller argocd-applicationset-controller argocd-redis argocd-redis-secret-init argocd-repo-server argocd-server "
[[ "$names" == "$expected" ]] || fail "інший склад подів: $names"

# Кожна вимога рахується на кожен контейнер, зокрема init-контейнери.
for doc in "${workloads[@]}"; do
  name="$(doc_name "$doc")"
  containers="$(count '^ *(- )?image:' "$doc")"
  ((containers > 0)) || fail "$name: немає контейнерів"
  pinned="$(count '^ *(- )?image: "?(quay\.io/argoproj/argocd:v3\.6\.7|docker\.io/library/redis:8\.6\.10-alpine)@sha256:[0-9a-f]{64}"?$' "$doc")"
  ((pinned == containers)) || fail "$name: образ без закріпленої версії й digest"
  for want in '^ *limits:' '^ *requests:' 'readOnlyRootFilesystem: true' 'allowPrivilegeEscalation: false' '- ALL$'; do
    have="$(count "$want" "$doc")"
    ((have == containers)) || fail "$name: '$want' $have із $containers контейнерів"
  done
  grep -q 'runAsNonRoot: true' "$doc" || fail "$name: запуск від root"
  grep -q 'type: RuntimeDefault' "$doc" || fail "$name: немає seccomp"
  if grep -Eq 'privileged: true|hostNetwork: true|hostPath:' "$doc"; then fail "$name: доступ до вузла"; fi
  if [[ "$name" == argocd-applicationset-controller ]]; then
    grep -qx '  replicas: 0' "$doc" || fail "$name: має бути вимкнений"
  fi
done

# Без Dex і сповіщень, локального admin, exec і паролів у рендері.
if grep -Eq '^  name: argocd-(dex|notifications)' "$out"; then fail "увімкнено зайвий компонент"; fi
grep -Eq '^  admin\.enabled: "?false"?$' "$out" || fail "локальний admin увімкнений"
grep -Eq '^  exec\.enabled: "?false"?$' "$out" || fail "exec увімкнений"
grep -Eq "^  policy\.default: [\"']{2}\$" "$out" || fail "є права за замовчуванням"
if grep -Eq 'users\.anonymous\.enabled: "?true' "$out"; then fail "анонімний доступ"; fi
mapfile -t secrets < <(docs Secret)
for doc in "${secrets[@]}"; do
  if grep -Eq '^(data|stringData):' "$doc"; then fail "$(doc_name "$doc"): Secret зі значеннями в Git"; fi
done

# Сервер читає лише перелічене й не бачить секретів інших просторів.
server_role=
for doc in $(docs ClusterRole); do
  case "$(doc_name "$doc")" in
    argocd-server) server_role="$doc" ;;
    argocd-application-controller) ;;
    *) fail "зайвий ClusterRole $(doc_name "$doc")" ;;
  esac
done
[[ -n "$server_role" ]] || fail "немає ClusterRole сервера"
if grep -Eq '(delete|patch|update|create|secrets)' "$server_role"; then fail "сервер має зайві права"; fi
# Довільні групи заборонені, а в core також довільні ресурси.
awk '/- apiGroups:/ { g = 1; core = 0; next } /resources:/ { g = 0; r = 1; next } /verbs:/ { r = 0 }
  g && /\*/ { bad = 1 } g && /- ""$/ { core = 1 } r && core && /\*/ { bad = 1 } END { exit bad }' "$server_role" ||
  fail "сервер має довільні права"

# Кожен под обмежений рівно однією політикою в обох напрямках.
mapfile -t policies < <(docs NetworkPolicy)
((${#policies[@]} == ${#workloads[@]})) || fail "NetworkPolicy ${#policies[@]}, подів ${#workloads[@]}"
for doc in "${workloads[@]}"; do
  name="$(doc_name "$doc")"
  matched=0
  for policy_doc in "${policies[@]}"; do
    grep -qx "      app.kubernetes.io/name: $name" < <(grep -A2 '^  podSelector:' "$policy_doc") && matched=$((matched + 1))
  done
  ((matched == 1)) || fail "$name: політик $matched замість однієї"
  grep -qx "        app.kubernetes.io/name: $name" "$doc" || fail "$name: немає пода з такою міткою"
done
for doc in "${policies[@]}"; do
  grep -q 'policyTypes: \[Ingress, Egress\]' "$doc" || fail "політика не обмежує обидва напрямки"
done

# Keycloak sign-in (003 T015): only prod has a login address that both a browser and the pod can reach.
helm template argocd "$work/chart" --namespace argocd --kube-version "$kube" -f "$chart/values-prod.yaml" >"$work/prod.yaml" ||
  fail "values-prod.yaml does not render"
helm template argocd "$work/chart" --namespace argocd --kube-version "$kube" -f "$chart/values-local.yaml" >"$work/local.yaml"
venv=.local/venv-argocd
python3 -m venv "$venv"
"$venv/bin/pip" install -q --require-hashes -r observability/alerts/tests/requirements.txt
"$venv/bin/python" -B - "$out" "$work/local.yaml" "$work/prod.yaml" <<'PY' || fail "Keycloak sign-in"
import json, pathlib, re, sys, yaml

base, local, prod = ([d for d in yaml.safe_load_all(open(p)) if d] for p in sys.argv[1:])


def config(docs, name):
    return next(d for d in docs if d["kind"] == "ConfigMap" and d["metadata"]["name"] == name)["data"]


def cilium(docs):
    return [d for d in docs if d["kind"] == "CiliumNetworkPolicy"]


errors = []


def check(ok, message):
    if not ok:
        errors.append(message)


groups = json.loads(pathlib.Path("infra/modules/keycloak/access.json").read_text())["services"]["argocd"]
for docs, profile in ((base, "base"), (local, "local"), (prod, "prod")):
    rbac = config(docs, "argocd-rbac-cm")
    rules = [line.strip() for line in rbac.get("policy.csv", "").splitlines() if line.strip()]
    # Administration is granted for an hour only (contracts/groups.md), so the standing role reads.
    check(rules == [f"g, {group}, role:readonly" for group in groups], f"{profile}: policy.csv {rules}")
    check(rbac.get("policy.default") == "", f"{profile}: a signed-in user without a group gets rights")
    check(rbac.get("scopes") == "[groups]", f"{profile}: rights do not come from the groups claim")
for docs, profile in ((base, "base"), (local, "local")):
    check("oidc.config" not in config(docs, "argocd-cm"), f"{profile}: sign-in is configured")
    check(not cilium(docs), f"{profile}: extra network policy")

cm = config(prod, "argocd-cm")
oidc = yaml.safe_load(cm.get("oidc.config", "{}"))
check(re.fullmatch(r"https://[^/]+/realms/platform", oidc.get("issuer", "")), "issuer")
check(oidc.get("clientID") == "argocd", "clientID")
check(oidc.get("clientSecret") == "$argocd-oidc:clientSecret", "clientSecret is not a reference to a Secret")
check(oidc.get("enablePKCEAuthentication") is True, "the Keycloak client requires PKCE")
check(oidc.get("requestedScopes") == ["openid", "profile", "email"], "requestedScopes: the realm has no groups scope")
example = pathlib.Path("infra/envs/prod/services/terraform.tfvars.example").read_text()
check(f'"{cm.get("url")}/auth/callback"' in example, "url does not match the redirect URI of the client")

policies = cilium(prod)
check(len(policies) == 1, "prod needs exactly one rule to the login page")
for policy in policies:
    spec = policy["spec"]
    check(spec["endpointSelector"] == {"matchLabels": {"app.kubernetes.io/name": "argocd-server"}}, "selector")
    check(spec.get("egress") == [{"toEntities": ["host", "remote-node", "ingress"],
                                  "toPorts": [{"ports": [{"port": "443", "protocol": "TCP"}]}]}], "egress")
    check("ingress" not in spec, "no inbound connection is opened")
for error in errors:
    print(f"FAIL: {error}", file=sys.stderr)
sys.exit(1 if errors else 0)
PY

# Політика образів перевіряє всі поди й відхиляє образ без digest.
policy=policies/images/public-images.yaml
for doc in "${workloads[@]}"; do
  echo ---
  cat "$doc"
done >"$work/workloads.yaml"
kyverno apply "$policy" --resource "$work/workloads.yaml" >"$work/allowed.log" 2>&1 ||
  fail "образи відхилено: $(cat "$work/allowed.log")"
grep -Eq "pass: ${#workloads[@]}, fail: 0, warn: 0, error: 0, skip: 0" "$work/allowed.log" ||
  fail "політика образів не перевірила всі поди: $(cat "$work/allowed.log")"
sed -E 's/@sha256:[0-9a-f]{64}//' "$work/workloads.yaml" >"$work/tag-only.yaml"
if kyverno apply "$policy" --resource "$work/tag-only.yaml" >"$work/denied.log" 2>&1; then
  fail "образ без digest не відхилено"
fi
grep -Eq 'fail: [1-9]' "$work/denied.log" || fail "відмова не від політики: $(cat "$work/denied.log")"

echo "PASS: Argo CD"
