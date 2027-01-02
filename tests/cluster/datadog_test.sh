#!/usr/bin/env bash
# Checks the Datadog agent chart without a cluster: no text collection, pinned images, narrow access (004/T008).
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/../.."

fail() {
  echo "FAIL: $*" >&2
  exit 1
}

chart=platform/monitoring/datadog
for file in Chart.yaml Chart.lock values.yaml network-policy.yaml README.md; do
  [[ -f "$chart/$file" ]] || fail "$chart/$file: missing"
done

mkdir -p .local
work="$(mktemp -d "$PWD/.local/datadog-test.XXXXXX")"
trap 'rm -rf "${work:?}"' EXIT
export HELM_REPOSITORY_CONFIG=$work/repositories.yaml HELM_REPOSITORY_CACHE=$work/repository

# Dependencies are downloaded into a copy, so no archive lands in the repository.
cp -R "$chart" "$work/chart"
rm -rf "$work/chart/charts"
helm repo add datadog https://helm.datadoghq.com >/dev/null
helm repo add prometheus-community https://prometheus-community.github.io/helm-charts >/dev/null
helm dependency build "$work/chart" >/dev/null
echo "180841e4f58f8fdf0c9f767a36060ee25c39c160d67f6b06b703fb6b1cfca0a2  $work/chart/charts/datadog-3.293.1.tgz" |
  sha256sum --check --status || fail "the chart archive changed"

kube="$(sed -n 's/^kubernetes_version=//p' scripts/local/up.sh)"
render() {
  helm template datadog "$work/chart" --namespace datadog --kube-version "$kube" --skip-tests "$@"
}
out=$work/rendered.yaml
render >"$out" || fail "helm template failed"
kubeconform -strict -ignore-missing-schemas -kubernetes-version "$kube" "$out" || fail "Kubernetes schemas"

images="$(sed -nE 's/^ +(- )?image: "?([^"]+)"?$/\2/p' "$out" | sort -u)"
[[ $(wc -l <<<"$images") -eq 2 ]] || fail "expected the agent and cluster-agent images: $images"
if grep -vE '^docker\.io/datadog/(agent|cluster-agent)(:[0-9.]+)?@sha256:[0-9a-f]{64}$' <<<"$images"; then
  fail "image without digest or outside docker.io/datadog"
fi

# env_is <name> <value>: the variable is set and never set to anything else
env_is() {
  local values
  values=$(awk -v name="$1" '$0 ~ "- name: \"?" name "\"?$" { getline; sub(/^ *value: */, ""); gsub(/"| /, ""); print }' "$out" | sort -u)
  [[ $values == "$2" ]] || fail "$1 must be $2, got '${values}'"
}
env_is DD_SITE datadoghq.eu
for name in DD_LOGS_ENABLED DD_LOGS_CONFIG_CONTAINER_COLLECT_ALL DD_APM_ENABLED DD_PROCESS_CONFIG_PROCESS_COLLECTION_ENABLED \
  DD_PROCESS_CONFIG_CONTAINER_COLLECTION_ENABLED DD_PROCESS_AGENT_DISCOVERY_ENABLED \
  DD_ORCHESTRATOR_EXPLORER_ENABLED DD_REMOTE_CONFIGURATION_ENABLED DD_OTLP_CONFIG_LOGS_ENABLED DD_AGENT_TELEMETRY_ENABLED; do
  env_is "$name" false
done
events=$(grep -A1 -E 'name: "?DD_COLLECT_KUBERNETES_EVENTS"?$' "$out" || true)
if [[ $events == *true* ]]; then fail "Kubernetes events are collected"; fi

if grep -E '^kind: (Secret|MutatingWebhookConfiguration|CustomResourceDefinition)$' "$out"; then
  fail "no Secret, admission webhook or CRD may be rendered"
fi
if grep -E '^ +(- )?name: "?(trace-agent|process-agent|system-probe|security-agent|otel-agent|private-action-runner)"?$' "$out"; then
  fail "a collector of traces, processes or payloads is rendered"
fi
if grep -E 'containerPort: (8126|4317|4318)$|hostPort:|DD_OTLP_CONFIG_RECEIVER|path: /var/run/datadog|/var/log/pods|/var/lib/docker/containers' "$out"; then
  fail "an intake for application data or a log path is rendered"
fi
# DogStatsD accepts events with text: only its own pod may reach it.
if grep -A1 -E 'name: "?DD_DOGSTATSD_NON_LOCAL_TRAFFIC"?$' "$out" | grep true >/dev/null; then fail "DogStatsD is open to other pods"; fi
awk '/^---/ { role = 0 } /^kind: (Cluster)?Role$/ { role = 1 } role' "$out" >"$work/roles.yaml"
if grep -E '\bsecrets\b|\bpods/(log|exec)\b|nodes/proxy|"\*"' "$work/roles.yaml"; then fail "the roles reach secrets, logs or everything"; fi

# The node agent mounts these paths and nothing else: no /var/run, so no container runtime socket.
mounts=$(grep -A1 -E '^ +- hostPath:' "$out" | sed -nE 's/^ +path: //p' | sort -u | tr '\n' ' ')
[[ $mounts == "/etc/os-release /proc /sys/fs/cgroup " ]] || fail "unexpected host paths: $mounts"

# The roles may write only what leader election and event reporting need.
python3 -m venv "$work/venv"
"$work/venv/bin/pip" install -q --require-hashes -r scripts/ci/requirements.txt
"$work/venv/bin/python" - "$out" <<'PY' || fail "the roles write ConfigMaps or gateway resources"
import sys

import yaml

election = {"datadog-leader-election"}
gateway = ("gateway", "httproute", "grpcroute", "envoy", "istio", "referencegrant")
problems = []
for document in yaml.safe_load_all(open(sys.argv[1], encoding="utf-8")):
    if not document or document["kind"] not in ("Role", "ClusterRole"):
        continue
    for rule in document.get("rules", []):
        writes = set(rule.get("verbs", [])) - {"get", "list", "watch", "use"}
        if not writes:
            continue
        resources = set(rule.get("resources", []))
        names = set(rule.get("resourceNames", []))
        where = f"{document['metadata']['name']}: {sorted(writes)} {rule.get('apiGroups')} {sorted(resources)}"
        if any(word in item.lower() for item in [*rule.get("apiGroups", []), *resources] for word in gateway):
            problems.append(where)
        elif "*" in resources:
            problems.append(where)
        elif "configmaps" in resources:
            # The chart always lets leader election create its ConfigMap, which RBAC cannot limit by name.
            create = writes == {"create"} and resources == {"configmaps", "events"}
            update = writes == {"update"} and names and names <= election
            if not (create or update):
                problems.append(where)
print("\n".join(problems))
sys.exit(1 if problems else 0)
PY

grep -qF 'ad_identifiers' "$out" || fail "no DCGM check"
grep -qF 'DCGM_FI_DEV_GPU_UTIL_RATIO: gpu_utilization' "$out" || fail "the new DCGM metric name is not mapped"

# Turning any collection on must stop the render.
for flag in logs.enabled logs.containerCollectAll apm.portEnabled apm.socketEnabled apm.instrumentation.enabled \
  processAgent.processCollection processAgent.containerCollection orchestratorExplorer.enabled \
  remoteConfiguration.enabled collectEvents discovery.enabled otlp.receiver.protocols.grpc.enabled otlp.receiver.protocols.http.enabled \
  networkMonitoring.enabled serviceMonitoring.enabled securityAgent.compliance.enabled securityAgent.runtime.enabled \
  privateActionRunner.enabled dataObservability.enabled dataSecurity.enabled sbom.containerImage.enabled sbom.host.enabled \
  processAgent.enabled dogstatsd.useHostPort dogstatsd.nonLocalTraffic containerRuntimeSupport.enabled \
  appsec.injector.enabled appsec.injector.rbac.create; do
  if render --set "datadog.datadog.$flag=true" >"$work/rejected.log" 2>&1; then fail "renders with $flag on"; fi
  # Instrumentation is already refused by the chart without its admission controller.
  grep -qE 'text collection|disabled the admission controller|Container runtime support has to be enabled' "$work/rejected.log" ||
    fail "$flag: unexpected error: $(cat "$work/rejected.log")"
done
for flag in datadog.clusterAgent.admissionController.enabled datadog.remoteConfiguration.enabled \
  datadog.clusterAgent.privateActionRunner.enabled datadog.agents.useHostNetwork datadog.clusterAgent.useHostNetwork; do
  if render --set "$flag=true" >"$work/rejected.log" 2>&1; then fail "renders with $flag on"; fi
  grep -qF 'text collection' "$work/rejected.log" || fail "$flag: unexpected error: $(cat "$work/rejected.log")"
done

# Limits, digests and privileges pass; root and hostPath are the known exceptions of the node agent (003/T028).
for rules in policies/images/public-images.yaml policies/pods/require-limits.yaml; do
  kyverno apply "$rules" --resource "$out" >"$work/admission.log" 2>&1 || fail "$rules: $(cat "$work/admission.log")"
  grep -Eq 'pass: [1-9][0-9]*, fail: 0, warn: 0, error: 0' "$work/admission.log" || fail "$rules checked nothing"
done
if kyverno apply policies/pods/disallow-privileges.yaml --resource "$out" >"$work/admission.log" 2>&1; then
  fail "the node agent no longer needs a hostPath exception: update this test and the README"
fi
if grep -E 'Privileged containers|allowPrivilegeEscalation|drop ALL|capability may|Host network' "$work/admission.log"; then
  fail "only hostPath may break disallow-privileges"
fi

# With the prod exceptions no pod is rejected: the cluster agent runs as non-root, only the node agent is excepted.
kyverno apply policies/pods/*.yaml --resource "$out" --exception clusters/prod/policies.yaml >"$work/admission.log" 2>&1 ||
  fail "a pod policy rejects Datadog: $(cat "$work/admission.log")"
grep -Eq 'pass: [1-9][0-9]*, fail: 0, warn: 0, error: 0' "$work/admission.log" || fail "the pod policies checked nothing"

policy=$chart/network-policy.yaml
grep -q 'datadoghq.eu' "$policy" || fail "egress to the EU site is not allowed"
if grep -E 'datadoghq\.com|toEntities: \[[^]]*(world|all)|0\.0\.0\.0/0' "$policy"; then fail "egress reaches more than the EU site"; fi

echo "PASS: Datadog agent"
