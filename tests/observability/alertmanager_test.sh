#!/usr/bin/env bash
# Checks the Alertmanager chart without a cluster; the chart and amtool are downloaded and pinned by sha256.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/../.."

fail() {
  echo "FAIL: $*" >&2
  exit 1
}

chart=platform/monitoring/alertmanager
for file in "$chart"/{Chart.yaml,Chart.lock,values.yaml,values-prod.yaml,network-policy.yaml,README.md}; do
  [[ -f "$file" ]] || fail "$file: missing service file"
done

version=2.6.1
sha256=155592293fb7b4ccb62aed32ab93874ee0d2700b3a1698eef3335de6c0780ccc
repo=https://prometheus-community.github.io/helm-charts
for file in Chart.yaml Chart.lock; do
  grep -Eq "^ *(- )?version: $version\$" "$chart/$file" || fail "$file: chart version is not $version"
done

mkdir -p .local
work="$(mktemp -d "$PWD/.local/alertmanager-test.XXXXXX")"
trap 'rm -rf "$work"' EXIT

amtool_version=0.35.1
amtool_sha256=626bb9ae4486e14044705a6d6a0394f2ad8e3bf40df918f18f15b3d3775aa069
amtool_dir="alertmanager-$amtool_version.linux-amd64"
curl -fsSL --retry 3 -o "$work/amtool.tar.gz" \
  "https://github.com/prometheus/alertmanager/releases/download/v$amtool_version/$amtool_dir.tar.gz"
echo "$amtool_sha256  $work/amtool.tar.gz" | sha256sum --check --quiet || fail "amtool archive changed"
tar -xzf "$work/amtool.tar.gz" -C "$work" "$amtool_dir/amtool"
amtool="$work/$amtool_dir/amtool"

cp -R "$chart" "$work/chart"
rm -rf "$work/chart/charts"
mkdir "$work/chart/charts"
helm pull alertmanager --repo "$repo" --version "$version" --destination "$work/chart/charts" >/dev/null
echo "$sha256  $work/chart/charts/alertmanager-$version.tgz" | sha256sum --check --quiet || fail "chart archive changed"

for profile in local prod; do
  options=()
  [[ ! -f "$work/chart/values-$profile.yaml" ]] || options=(-f "$work/chart/values-$profile.yaml")
  out="$work/$profile.yaml"
  helm template alertmanager "$work/chart" --namespace monitoring --kube-version 1.37.4 "${options[@]}" >"$out"
  # ExternalSecret has no built-in schema.
  kubeconform -strict -summary -kubernetes-version 1.37.4 -schema-location default \
    -schema-location 'https://raw.githubusercontent.com/datreeio/CRDs-catalog/b2fda0af6c83ddb67f0f3190d0170c5daac622e6/{{.Group}}/{{.ResourceKind}}_{{.ResourceAPIVersion}}.json' \
    "$out" || fail "$profile: Kubernetes 1.37 schemas"

  python3 -B - "$out" "$work" "$profile" <<'PY'
import pathlib, re, sys, yaml

docs = [d for d in yaml.safe_load_all(open(sys.argv[1])) if d]
work, profile = pathlib.Path(sys.argv[2]), sys.argv[3]
errors = []


def check(ok, message):
    if not ok:
        errors.append(f"{profile}: {message}")


def kind(name):
    return {d["metadata"]["name"]: d for d in docs if d["kind"] == name}


workloads = {**kind("StatefulSet"), **kind("Deployment")}
expected = {"alertmanager"} | ({"alertmanager-test-receiver"} if profile == "local" else set())
check(set(workloads) == expected, f"workloads: {sorted(workloads)}")
for name, workload in workloads.items():
    pod = workload["spec"]["template"]["spec"]
    check(pod.get("automountServiceAccountToken") is False, f"{name}: API token")
    check(len(pod["containers"]) == 1 and not pod.get("initContainers"), f"{name}: extra containers")
    for container in pod["containers"]:
        own = {**pod.get("securityContext", {}), **container.get("securityContext", {})}
        check(own.get("runAsNonRoot") is True and own.get("readOnlyRootFilesystem") is True, f"{name}: security")
        check(own.get("capabilities") == {"drop": ["ALL"]}, f"{name}: capabilities")
        check(own.get("allowPrivilegeEscalation") is False, f"{name}: privilege escalation")
        check(container.get("resources", {}).get("limits"), f"{name}: resource limits")
        check(re.search(r"@sha256:[0-9a-f]{64}$", container["image"]), f"{name}: image without digest")
for other in ("Secret", "Role", "ClusterRole", "Ingress"):
    check(not kind(other), f"unexpected {other}: {sorted(kind(other))}")

policies = kind("NetworkPolicy")
for name in workloads:
    labels = workloads[name]["spec"]["template"]["metadata"]["labels"]
    selected = [p for p in policies.values() if p["spec"]["podSelector"]["matchLabels"].items() <= labels.items()]
    types = {t for p in selected for t in p["spec"]["policyTypes"]}
    check(types == {"Ingress", "Egress"}, f"{name}: not denied by default")
    for policy in selected:
        for rule in policy["spec"].get("ingress", []):
            check(rule.get("from") and rule.get("ports"), f"{name}: ingress without source or port")
        for rule in policy["spec"].get("egress", []):
            check(rule.get("ports"), f"{name}: egress without port")

config = kind("ConfigMap")["alertmanager"]["data"]["alertmanager.yml"]
(work / f"config-{profile}.yml").write_text(config)
with open(work / f"workloads-{profile}.yaml", "w") as file:
    yaml.safe_dump_all(workloads.values(), file)
if errors:
    sys.exit("FAIL: " + "; ".join(errors))
PY

  "$amtool" check-config "$work/config-$profile.yml" || fail "$profile: Alertmanager configuration"

  # amtool resolves matchers only; active times are checked by alertmanager_routing_test.py.
  "$amtool" config routes test --config.file="$work/config-$profile.yml" --verify.receivers=on-call \
    service=gpu night_page=true >/dev/null || fail "$profile: the night page does not reach on-call only"
  "$amtool" config routes test --config.file="$work/config-$profile.yml" --verify.receivers=on-call,jira \
    service=gateway >/dev/null || fail "$profile: other alerts are not routed to on-call and jira"

  policy=policies/images/public-images.yaml
  kyverno apply "$policy" --resource "$work/workloads-$profile.yaml" >"$work/images.log" 2>&1 ||
    fail "$profile: images rejected: $(cat "$work/images.log")"
  grep -Eq 'pass: [1-9][0-9]*, fail: 0, warn: 0, error: 0, skip: 0' "$work/images.log" ||
    fail "$profile: the image policy did not check the images: $(cat "$work/images.log")"
done

echo "PASS: Alertmanager"
