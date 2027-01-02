#!/usr/bin/env bash
# Перевіряє чарт Prometheus без кластера; архів чарта завантажується з репозиторію prometheus-community.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/../.."

fail() {
  echo "FAIL: $*" >&2
  exit 1
}

chart=platform/monitoring/prometheus
for file in "$chart"/{Chart.yaml,Chart.lock,values.yaml,network-policy.yaml,README.md,templates/network-policy.yaml,templates/rules.yaml}; do
  [[ -f "$file" ]] || fail "$file: немає файлу сервісу"
done

version=31.3.4
sha256=7e6824d970dab6cc75bf1896e9d938174843a759809d9918a47f6ef58cf8c97a
repo=https://prometheus-community.github.io/helm-charts
for file in Chart.yaml Chart.lock; do
  grep -Eq "^ *(- )?version: $version\$" "$chart/$file" || fail "$file: версія чарта не $version"
done

mkdir -p .local
work="$(mktemp -d "$PWD/.local/prometheus-test.XXXXXX")"
trap 'rm -rf "$work"' EXIT
# Копія зберігає відносні посилання на observability/, як у репозиторії.
mkdir -p "$work/repo/platform/monitoring"
cp -R "$chart" "$work/repo/$chart"
cp -R observability "$work/repo/observability"
rm -rf "$work/repo/$chart/charts"
mkdir "$work/repo/$chart/charts"
helm pull prometheus --repo "$repo" --version "$version" --destination "$work/repo/$chart/charts" >/dev/null
echo "$sha256  $work/repo/$chart/charts/prometheus-$version.tgz" | sha256sum --check --quiet || fail "архів чарта змінився"

out="$work/rendered.yaml"
helm template prometheus "$work/repo/$chart" --namespace monitoring --kube-version 1.37.4 --include-crds >"$out"
kubeconform -strict -summary -kubernetes-version 1.37.4 "$out" || fail "схеми Kubernetes 1.37"

python3 -B - "$out" "$work" <<'PY'
import pathlib, re, sys, yaml

docs = [d for d in yaml.safe_load_all(open(sys.argv[1])) if d]
work = pathlib.Path(sys.argv[2])
errors = []


def check(ok, message):
    if not ok:
        errors.append(message)


def kind(name):
    return {d["metadata"]["name"]: d for d in docs if d["kind"] == name}


deployments = kind("Deployment")
check(set(deployments) == {"prometheus", "kube-state-metrics"}, f"Deployment: {sorted(deployments)}")
for other in ("StatefulSet", "DaemonSet", "Job", "Pod", "Secret", "Role"):
    check(not kind(other), f"зайвий {other}: {sorted(kind(other))}")

for name, deployment in deployments.items():
    pod = deployment["spec"]["template"]["spec"]
    check(deployment["spec"]["replicas"] == 1, f"{name}: replicas")
    # Чарт kube-state-metrics не дає задати enableServiceLinks.
    check(name != "prometheus" or pod.get("enableServiceLinks") is False, f"{name}: enableServiceLinks")
    check(not pod.get("hostNetwork") and not any("hostPath" in v for v in pod.get("volumes", [])), f"{name}: доступ до вузла")
    security = pod.get("securityContext", {})
    check(security.get("runAsNonRoot") is True, f"{name}: runAsNonRoot")
    check(security.get("seccompProfile") == {"type": "RuntimeDefault"}, f"{name}: seccomp")
    check(len(pod["containers"]) == 1 and not pod.get("initContainers"), f"{name}: зайві контейнери")
    for container in pod["containers"]:
        own = container.get("securityContext", {})
        check(own.get("readOnlyRootFilesystem") is True, f"{name}: readOnlyRootFilesystem")
        check(own.get("allowPrivilegeEscalation") is False, f"{name}: allowPrivilegeEscalation")
        check(own.get("capabilities") == {"drop": ["ALL"]}, f"{name}: capabilities")
        resources = container.get("resources", {})
        check(resources.get("requests") and resources.get("limits"), f"{name}: межі ресурсів")
        check(re.search(r"@sha256:[0-9a-f]{64}$", container["image"]), f"{name}: образ без digest {container['image']}")

server = deployments.get("prometheus")
if server:
    template = server["spec"]["template"]
    check(template["metadata"]["labels"].get("app.kubernetes.io/name") == "prometheus", "мітка пода prometheus")
    check(template["spec"].get("automountServiceAccountToken") is False, "Prometheus не потрібен токен API")
    args = template["spec"]["containers"][0]["args"]
    for flag in ("--storage.tsdb.retention.time=24h", "--storage.tsdb.retention.size=4GB", "--config.auto-reload"):
        check(flag in args, f"немає {flag}")
    for flag in ("--web.enable-lifecycle", "--web.enable-admin-api", "--web.enable-remote-write-receiver"):
        check(not any(a.startswith(flag) for a in args), f"увімкнено {flag}")

service = kind("Service").get("prometheus")
check(service and [p["port"] for p in service["spec"]["ports"]] == [9090], "Service prometheus має порт 9090")

# Кожна kube_* метрика з правил потребує ввімкненого колектора.
ksm = deployments.get("kube-state-metrics")
if ksm:
    args = ksm["spec"]["template"]["spec"]["containers"][0]["args"]
    collectors = {c for a in args if a.startswith("--resources=") for c in a.split("=", 1)[1].split(",")}
    text = "".join(p.read_text() for p in pathlib.Path("observability/alerts").glob("*.yaml"))
    needed = {f"{resource}s" for resource in re.findall(r"\bkube_([a-z]+)_\w+", text)}
    check(needed, "у правилах не знайдено kube_* метрик")
    check(needed <= collectors, f"немає колекторів KSM: {sorted(needed - collectors)}")

# Лише kube-state-metrics читає API, і лише переліченi ресурси.
roles = kind("ClusterRole")
check(set(roles) == {"kube-state-metrics"}, f"ClusterRole: {sorted(roles)}")
allowed = {"deployments", "pods", "horizontalpodautoscalers", "cronjobs", "jobs", "statefulsets", "poddisruptionbudgets"}
for role in roles.values():
    for rule in role["rules"]:
        check(set(rule["resources"]) <= allowed, f"зайві ресурси {rule['resources']}")
        check(set(rule["verbs"]) <= {"list", "watch"}, f"зайві дії {rule['verbs']}")

config = yaml.safe_load(kind("ConfigMap")["prometheus"]["data"]["prometheus.yml"])
check(config["global"]["scrape_interval"] == "30s", "global scrape_interval")
check(config["global"]["evaluation_interval"] == "30s", "evaluation_interval")
check("remote_write" not in config, "remote_write is not part of T005")
targets = [t for a in config.get("alerting", {}).get("alertmanagers", []) for s in a.get("static_configs", []) for t in s["targets"]]
check(targets == ["alertmanager.monitoring.svc:9093"], f"alerts are not sent to Alertmanager: {targets}")
jobs = {j["job_name"]: j for j in config["scrape_configs"]}
# 005 T024: every vLLM server of the prod catalog reports its cache metrics.
records = [yaml.safe_load(p.read_text()) for p in sorted(pathlib.Path("serving/catalog/prod").glob("*.yaml"))]
served = sorted(r["name"] for r in records if r["engine"] == "vllm")
check(served, "no vLLM record in the prod catalog")
expected = {"prometheus", "kube-state-metrics", "loki", "keda-operator", "local-simulator", "model-gateway", "queue", *served}
check(set(jobs) == expected, f"jobs: {sorted(jobs)}")
for name, job in jobs.items():
    check(job.get("scrape_interval", "30s") in ("15s", "30s"), f"{name}: scrape_interval понад 30s")
    allowed_keys = {"job_name", "scrape_interval", "honor_labels", "static_configs", "dns_sd_configs", "relabel_configs"}
    check(set(job) <= allowed_keys, f"{name}: {sorted(job)}")
    if "dns_sd_configs" in job:
        target = {"local-simulator": "models", "model-gateway": "envoy-gateway-system", "queue": "queue", **dict.fromkeys(served, "models")}.get(name)
        check({"target_label": "namespace", "replacement": target} in job["relabel_configs"], f"{name}: no namespace label")
    for static in job.get("static_configs", []):
        check(static.get("labels", {}).get("namespace"), f"{name}: ціль без мітки namespace")
check(jobs.get("kube-state-metrics", {}).get("honor_labels") is True, "KSM без honor_labels")

# Правила в кластері ті самі, що й у observability/alerts.
rules = kind("ConfigMap").get("prometheus-rules", {}).get("data", {})
sources = {p.name: p.read_text() for p in pathlib.Path("observability/alerts").glob("*.yaml")}
check(rules == sources, "prometheus-rules не збігається з observability/alerts")
check(config.get("rule_files") == ["/etc/rules/*.yaml"], "rule_files")
if server:
    volumes = {v["name"]: v for v in server["spec"]["template"]["spec"]["volumes"]}
    mounts = server["spec"]["template"]["spec"]["containers"][0]["volumeMounts"]
    found = [volumes[m["name"]].get("configMap", {}).get("name") for m in mounts if m["mountPath"] == "/etc/rules"]
    check(found == ["prometheus-rules"], "правила не змонтовані в /etc/rules")

for name, text in rules.items():
    (work / name).write_text(text)
config["rule_files"] = [str(work / name) for name in rules]
(work / "prometheus.yml").write_text(yaml.safe_dump(config))

policies = kind("NetworkPolicy")
egress = policies.get("prometheus", {}).get("spec", {}).get("egress", [])
to_alertmanager = {"podSelector": {"matchLabels": {"app.kubernetes.io/name": "alertmanager"}}}
check(any(r.get("to") == [to_alertmanager] and [p["port"] for p in r["ports"]] == [9093] for r in egress), "no egress to Alertmanager")
gateway_dns = [{"names": ["model-gateway-metrics.envoy-gateway-system.svc.cluster.local"], "type": "A", "port": 1064}]
check(jobs.get("model-gateway", {}).get("dns_sd_configs") == gateway_dns, "model-gateway: scrape target")
to_gateway = {
    "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "envoy-gateway-system"}},
    "podSelector": {"matchLabels": {"gateway.envoyproxy.io/owning-gateway-name": "models"}},
}
check(any(r.get("to") == [to_gateway] and [p["port"] for p in r["ports"]] == [1064] for r in egress), "no egress to the gateway metrics")
# The queue is found by DNS, so it has no target and no alert until its headless Service exists (005 T021).
queue_dns = [{"names": ["queue-metrics.queue.svc.cluster.local"], "type": "A", "port": 9090}]
check(jobs.get("queue", {}).get("dns_sd_configs") == queue_dns, "queue: scrape target")
check("static_configs" not in jobs.get("queue", {}), "queue: a static target alerts while the service is not deployed")
to_queue = {
    "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "queue"}},
    "podSelector": {"matchLabels": {"app.kubernetes.io/name": "queue"}},
}
check(any(r.get("to") == [to_queue] and [p["port"] for p in r["ports"]] == [9090] for r in egress), "no egress to the queue metrics")
# A prod server is scraped through its headless Service, and both network policies admit exactly that direction.
from_prometheus = {
    "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "monitoring"}},
    "podSelector": {"matchLabels": {"app.kubernetes.io/name": "prometheus"}},
}
for name in served:
    dns = [{"names": [f"{name}.models.svc.cluster.local"], "type": "A", "port": 8000}]
    check(jobs.get(name, {}).get("dns_sd_configs") == dns, f"{name}: scrape target")
    to_server = {
        "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "models"}},
        "podSelector": {"matchLabels": {"app.kubernetes.io/instance": name}},
    }
    check(
        any(to_server in r.get("to", []) and [p["port"] for p in r["ports"]] == [8000] for r in egress),
        f"{name}: no egress from Prometheus",
    )
    app = yaml.safe_load(pathlib.Path(f"clusters/prod/apps/{name}.yaml").read_text())
    peers = app["spec"]["source"]["helm"]["valuesObject"]["network"]["ingressFrom"]
    check(from_prometheus in peers, f"{name}: the server does not admit Prometheus")
check(set(policies) == {"prometheus", "kube-state-metrics"}, f"NetworkPolicy: {sorted(policies)}")
for name, policy in policies.items():
    spec = policy["spec"]
    check(spec["policyTypes"] == ["Ingress", "Egress"], f"{name}: обидва напрямки")
    labels = deployments.get(name, {}).get("spec", {}).get("template", {}).get("metadata", {}).get("labels", {})
    selector = spec["podSelector"]["matchLabels"]
    check(selector.items() <= labels.items(), f"{name}: політика не обирає под")
    for rule in spec.get("ingress", []):
        check(rule.get("from") and rule.get("ports"), f"{name}: вхід без джерела чи порту")
    for rule in spec.get("egress", []):
        check(rule.get("ports"), f"{name}: вихід без порту")

if errors:
    sys.exit("FAIL: " + "; ".join(errors))

with open(work / "deployments.yaml", "w") as file:
    yaml.safe_dump_all(deployments.values(), file)
PY

promtool check config "$work/prometheus.yml" || fail "конфігурація Prometheus"

# Політика образів перевіряє обидва Deployment і відхиляє образ без digest.
policy=policies/images/public-images.yaml
kyverno apply "$policy" --resource "$work/deployments.yaml" >"$work/allowed.log" 2>&1 ||
  fail "образи відхилено: $(cat "$work/allowed.log")"
grep -Eq 'pass: 2, fail: 0, warn: 0, error: 0, skip: 0' "$work/allowed.log" ||
  fail "політика образів не перевірила всі образи: $(cat "$work/allowed.log")"
sed -E 's/@sha256:[0-9a-f]{64}//' "$work/deployments.yaml" >"$work/tag-only.yaml"
if kyverno apply "$policy" --resource "$work/tag-only.yaml" >"$work/denied.log" 2>&1; then
  fail "образ без digest не відхилено"
fi
grep -Eq 'fail: [1-9]' "$work/denied.log" || fail "відмова не від політики: $(cat "$work/denied.log")"

echo "PASS: Prometheus"
