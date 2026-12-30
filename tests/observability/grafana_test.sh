#!/usr/bin/env bash
# Перевіряє чарт Grafana без кластера; архів чарта завантажується з репозиторію grafana-community.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/../.."

fail() {
  echo "FAIL: $*" >&2
  exit 1
}

chart=platform/monitoring/grafana
for file in "$chart"/{Chart.yaml,Chart.lock,values.yaml,network-policy.yaml,README.md,templates/network-policy.yaml,templates/dashboards.yaml}; do
  [[ -f "$file" ]] || fail "$file: немає файлу сервісу"
done

version=15.7.1
sha256=828f6c8c34d18193ebe5af4a5132329463617bd7e1f357e70f65c9b704d6abf9
repo=https://grafana-community.github.io/helm-charts
for file in Chart.yaml Chart.lock; do
  grep -Eq "^ *(- )?version: $version\$" "$chart/$file" || fail "$file: версія чарта не $version"
done

mkdir -p .local
work="$(mktemp -d "$PWD/.local/grafana-test.XXXXXX")"
trap 'rm -rf "$work"' EXIT
# Копія зберігає відносні посилання на observability/, як у репозиторії.
mkdir -p "$work/repo/platform/monitoring"
cp -R "$chart" "$work/repo/$chart"
cp -R observability "$work/repo/observability"
rm -rf "$work/repo/$chart/charts"
mkdir "$work/repo/$chart/charts"
helm pull grafana --repo "$repo" --version "$version" --destination "$work/repo/$chart/charts" >/dev/null
echo "$sha256  $work/repo/$chart/charts/grafana-$version.tgz" | sha256sum --check --quiet || fail "архів чарта змінився"

out="$work/rendered.yaml"
helm template grafana "$work/repo/$chart" --namespace monitoring --kube-version 1.37.4 --include-crds >"$out"
kubeconform -strict -summary -kubernetes-version 1.37.4 "$out" || fail "схеми Kubernetes 1.37"

python3 -B - "$out" "$work" <<'PY'
import configparser, pathlib, re, sys, yaml

docs = [d for d in yaml.safe_load_all(open(sys.argv[1])) if d]
work = pathlib.Path(sys.argv[2])
errors = []


def check(ok, message):
    if not ok:
        errors.append(message)


def kind(name):
    return {d["metadata"]["name"]: d for d in docs if d["kind"] == name}


deployments = kind("Deployment")
check(set(deployments) == {"grafana"}, f"Deployment: {sorted(deployments)}")
# Без паролів у Git і в рендері, без прав у API.
for other in ("Secret", "Role", "RoleBinding", "ClusterRole", "ClusterRoleBinding", "Pod", "Job", "StatefulSet"):
    check(not kind(other), f"зайвий {other}: {sorted(kind(other))}")

deployment = deployments["grafana"]
pod = deployment["spec"]["template"]["spec"]
labels = deployment["spec"]["template"]["metadata"]["labels"]
check(pod.get("automountServiceAccountToken") is False, "Grafana не потрібен токен API")
check(pod.get("enableServiceLinks") is False, "enableServiceLinks")
check(pod.get("securityContext", {}).get("runAsNonRoot") is True, "runAsNonRoot")
check(pod.get("securityContext", {}).get("seccompProfile") == {"type": "RuntimeDefault"}, "seccomp")
check(len(pod["containers"]) == 1 and not pod.get("initContainers"), "зайві контейнери")
# the API server rejects duplicates, a render does not
for field, items in (("name", pod.get("volumes", [])), ("mountPath", pod["containers"][0].get("volumeMounts", []))):
    values = [i[field] for i in items]
    check(len(values) == len(set(values)), f"duplicate volume {field}: {values}")
for container in pod["containers"]:
    own = container.get("securityContext", {})
    check(own.get("readOnlyRootFilesystem") is True, "readOnlyRootFilesystem")
    check(own.get("allowPrivilegeEscalation") is False, "allowPrivilegeEscalation")
    check(own.get("capabilities") == {"drop": ["ALL"]}, "capabilities")
    resources = container.get("resources", {})
    check(resources.get("requests") and resources.get("limits"), "межі ресурсів")
    check(re.search(r"@sha256:[0-9a-f]{64}$", container["image"]), f"образ без digest {container['image']}")

env = {e["name"]: e for e in pod["containers"][0].get("env", [])}
check(env.get("GF_SECURITY_DISABLE_INITIAL_ADMIN_CREATION", {}).get("value") == "true", "початковий admin не вимкнений")
external = ("GF_SECURITY_SECRET_KEY", "GF_AUTH_GENERIC_OAUTH_CLIENT_SECRET", "GF_SERVER_ROOT_URL") + tuple(
    f"GF_AUTH_GENERIC_OAUTH_{n}_URL" for n in ("AUTH", "TOKEN", "API")
) + ("GF_AUTH_GENERIC_OAUTH_JWK_SET_URL",)
for name in external:
    ref = env.get(name, {}).get("valueFrom", {}).get("secretKeyRef", {})
    check(ref.get("name") == "grafana-oidc" and not ref.get("optional"), f"{name}: не з обовʼязкового Secret grafana-oidc")

configmaps = kind("ConfigMap")
ini = configparser.ConfigParser(interpolation=None)
ini.read_string(configmaps["grafana"]["data"]["grafana.ini"])
expected = {
    "auth": {"disable_login_form": "true", "login_maximum_inactive_lifetime_duration": "15m"},
    "auth.basic": {"enabled": "false"},
    "auth.anonymous": {"enabled": "false"},
    "auth.generic_oauth": {
        "enabled": "true",
        "use_pkce": "true",
        "use_refresh_token": "true",
        "validate_id_token": "true",
        "role_attribute_strict": "true",
        "role_attribute_path": "contains(groups[*], 'platform-admins') && 'Viewer'",
    },
    "users": {"allow_sign_up": "false"},
    "analytics": {"reporting_enabled": "false", "check_for_updates": "false", "check_for_plugin_updates": "false"},
    "security": {"disable_gravatar": "true"},
    "snapshots": {"external_enabled": "false"},
    "news": {"news_feed_enabled": "false"},
    "plugins": {"preinstall_disabled": "true"},
}
for section, values in expected.items():
    for key, value in values.items():
        got = ini.get(section, key, fallback=None)
        check(got == value, f"grafana.ini [{section}] {key} = {got}")
check(not re.search(r"(?m)^\s*(client_secret|secret_key|admin_password)\s*=", configmaps["grafana"]["data"]["grafana.ini"]), "секрет у grafana.ini")

sources = yaml.safe_load(configmaps["grafana"]["data"]["datasources.yaml"])["datasources"]
check([(s["type"], s["url"], s["isDefault"]) for s in sources] == [("prometheus", "http://prometheus.monitoring.svc:9090", True)], f"datasources: {sources}")

# Панелі в кластері ті самі, що й у observability/dashboards.
panels = configmaps.get("grafana-dashboards-platform", {}).get("data", {})
expected_panels = {p.name: p.read_text() for p in pathlib.Path("observability/dashboards").glob("*.json")}
check(panels == expected_panels, "панелі не збігаються з observability/dashboards")
volumes = {v["name"]: v.get("configMap", {}).get("name") for v in pod["volumes"]}
mounted = {volumes.get(m["name"]): m["mountPath"] for m in pod["containers"][0]["volumeMounts"]}
providers = yaml.safe_load(configmaps["grafana"]["data"]["dashboardproviders.yaml"])["providers"]
check([p["options"]["path"] for p in providers] == [mounted.get("grafana-dashboards-platform")], "панелі не змонтовані для provider")

policies = kind("NetworkPolicy")
check(set(policies) == {"grafana"}, f"NetworkPolicy: {sorted(policies)}")
spec = policies["grafana"]["spec"]
check(spec["policyTypes"] == ["Ingress", "Egress"], "обидва напрямки")
check(spec["podSelector"]["matchLabels"].items() <= labels.items(), "політика не обирає под")
check(not spec.get("ingress"), "вхід відкритий до появи шлюзу")
ports = sorted({p["port"] for rule in spec["egress"] for p in rule.get("ports", [])})
check(ports == [53, 8080, 9090] and all(r.get("to") and r.get("ports") for r in spec["egress"]), f"egress: {ports}")

if errors:
    sys.exit("FAIL: " + "; ".join(errors))

with open(work / "deployments.yaml", "w") as file:
    yaml.safe_dump_all(deployments.values(), file)
PY

# Політика образів перевіряє Deployment і відхиляє образ без digest.
policy=policies/images/public-images.yaml
kyverno apply "$policy" --resource "$work/deployments.yaml" >"$work/allowed.log" 2>&1 ||
  fail "образи відхилено: $(cat "$work/allowed.log")"
grep -Eq 'pass: 1, fail: 0, warn: 0, error: 0, skip: 0' "$work/allowed.log" ||
  fail "політика образів не перевірила образ: $(cat "$work/allowed.log")"
sed -E 's/@sha256:[0-9a-f]{64}//' "$work/deployments.yaml" >"$work/tag-only.yaml"
if kyverno apply "$policy" --resource "$work/tag-only.yaml" >"$work/denied.log" 2>&1; then
  fail "образ без digest не відхилено"
fi
grep -Eq 'fail: [1-9]' "$work/denied.log" || fail "відмова не від політики: $(cat "$work/denied.log")"

echo "PASS: Grafana"
