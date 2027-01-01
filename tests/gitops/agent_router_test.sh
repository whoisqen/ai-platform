#!/usr/bin/env bash
# Checks Agent Router and the gateway routes without a cluster; charts and schemas are downloaded.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/../.."

fail() {
  echo "FAIL: $*" >&2
  exit 1
}

chart=platform/network/agent-router
gateway=apps/gateway/chart
for file in "$chart"/{Chart.yaml,Chart.lock,values.yaml,network-policy.yaml,README.md,templates/network-policy.yaml} \
  "$gateway"/{Chart.yaml,values.yaml,values-local.yaml} apps/gateway/{routes.yaml,README.md}; do
  [[ -f "$file" ]] || fail "$file: service file is missing"
done

mkdir -p .local
work="$(mktemp -d "$PWD/.local/agent-router-test.XXXXXX")"
trap 'rm -rf "$work"' EXIT
cp -R "$chart" "$work/chart"
rm -rf "$work/chart/charts"
mkdir "$work/chart/charts" "$work/schemas"

# name, version, sha256 of the archive
while read -r name version sha256; do
  grep -Eq "^ *version: $version\$" <<<"$(grep -A2 -E "^ *- name: $name\$" "$chart/Chart.yaml")" ||
    fail "Chart.yaml: $name is not $version"
  grep -Eq "^ *version: $version\$" <<<"$(grep -A2 -E "^- name: $name\$" "$chart/Chart.lock")" ||
    fail "Chart.lock: $name is not $version"
  helm pull "oci://docker.io/envoyproxy/$name" --version "$version" --destination "$work/chart/charts" >/dev/null 2>&1 ||
    fail "$name: cannot pull the chart"
  echo "$sha256  $work/chart/charts/$name-$version.tgz" | sha256sum --check --quiet || fail "$name: the chart archive changed"
done <<'EOF'
gateway-crds-helm v1.10.1 7de95edc9356afe25345df83dbb70984a5f12c53ce4ce60463ee21dce737181c
ai-gateway-crds-helm v1.3.0 e8d185bb732a179e6ba6e9e61cd9c5cae766d7ea828b7c330785ec3b113a5951
gateway-helm v1.10.1 dfbd40989c21e3a75434e45c5bbf0ecd4cdf5a05443861eaa4f1d80782cc3148
ai-gateway-helm v1.3.0 9d6eb13de016ca51b4dd924ee9802ea64c278ebf7354823f6ff6e9789aa061aa
EOF

render() {
  helm template agent-router "$work/chart" --namespace envoy-gateway-system --include-crds
}
render >"$work/platform.yaml"
render >"$work/platform-again.yaml"
cmp -s "$work/platform.yaml" "$work/platform-again.yaml" || fail "render is not reproducible: Argo CD would see permanent drift"
helm template gateway "$gateway" --namespace envoy-gateway-system >"$work/default.yaml" -f apps/gateway/routes.yaml
helm template gateway "$gateway" --namespace envoy-gateway-system -f "$gateway/values-local.yaml" -f apps/gateway/routes.yaml >"$work/gateway.yaml"

# The file limits are off in every profile; only their schema is checked here.
helm template gateway "$gateway" --namespace envoy-gateway-system -f apps/gateway/routes.yaml -f apps/gateway/file-limits/values.yaml \
  --show-only templates/lua.yaml >"$work/file-limits.yaml"

# Model Services from serving/chart: same names and port as in the routes.
for model in "local-chat llamacpp" "local-simulator simulator"; do
  read -r name engine <<<"$model"
  helm template model serving/chart --namespace models --set "name=$name" --set "engine=$engine" \
    --set model=test --set pool=shared --set replicas.min=1 --set context.window=8192 \
    --set revision=test --set sha256=test >"$work/model-$name.yaml"
done

# Custom resource schemas come from the same CRDs; Gateway API ones are used only for validation.
helm template schemas "$work/chart/charts/gateway-crds-helm-v1.10.1.tgz" \
  --set crds.gatewayAPI.enabled=true --set crds.gatewayAPI.channel=standard >"$work/gateway-api.yaml"

python3 -B - "$work" <<'EOF'
import json, pathlib, re, sys
import yaml

work = pathlib.Path(sys.argv[1])


def load(name):
    return [d for d in yaml.safe_load_all((work / name).read_text()) if d]


def check(ok, message):
    if not ok:
        sys.exit(f"FAIL: {message}")


platform, gateway, default = load("platform.yaml"), load("gateway.yaml"), load("default.yaml")


def kind(docs, name):
    return [d for d in docs if d["kind"] == name]


def one(docs, name):
    found = kind(docs, name)
    check(len(found) == 1, f"expected one {name}, got {len(found)}")
    return found[0]


# One CRD owner: only Cilium installs Gateway API.
crds = kind(platform, "CustomResourceDefinition")
names = [c["metadata"]["name"] for c in crds]
check(len(names) == len(set(names)), "duplicate CRDs")
groups = sorted({c["spec"]["group"] for c in crds})
check(groups == ["aigateway.envoyproxy.io", "gateway.envoyproxy.io"], f"unexpected or missing CRD groups: {groups}")
check(len(crds) == 14, f"expected 14 CRDs, got {len(crds)}")
check(not kind(platform, "ValidatingAdmissionPolicy"), "the Gateway API upgrade policy belongs to the CRD owner")
check(not kind(platform + gateway, "Secret"), "the render contains a Secret")

# Every image is pinned by digest, including those that become pods only in a cluster.
pinned = re.compile(r"@sha256:[0-9a-f]{64}$")
images = []


def walk(node):
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "image" and isinstance(value, str):
                images.append(value)
            walk(value)
    elif isinstance(node, list):
        for value in node:
            walk(value)


workloads = [d for d in platform if d["kind"] in ("Deployment", "Job")]
walk(workloads)
walk(one(gateway, "EnvoyProxy"))
config = next(d for d in kind(platform, "ConfigMap") if "envoy-gateway.yaml" in d.get("data", {}))
config = yaml.safe_load(config["data"]["envoy-gateway.yaml"])
walk(config)
controller = next(d for d in workloads if d["metadata"]["name"] == "ai-gateway-controller")
args = controller["spec"]["template"]["spec"]["containers"][0]["args"]
images += [a.split("=", 1)[1] for a in args if a.startswith("--extProcImage=")]
check(len(images) >= 7, f"too few images found: {images}")
for image in images:
    check(pinned.search(image), f"image without digest: {image}")

# Envoy Gateway configuration required by Agent Router.
# enableLua is for the department label filter of apps/gateway.
check(config["extensionApis"] == {"enableBackend": True, "enableLua": True}, "extensionApis: only enableBackend and enableLua are needed")
check(config.get("proxyTopologyInjector", {}).get("disabled") is True, "topology injector is not disabled")
manager = config["extensionManager"]
check(manager["hooks"]["xdsTranslator"]["post"] == ["Translation", "Cluster", "Route"], "extensionManager: hooks")
service = next(d for d in kind(platform, "Service") if d["metadata"]["name"] == "ai-gateway-controller")
fqdn = manager["service"]["fqdn"]
check(fqdn["hostname"] == "ai-gateway-controller.envoy-gateway-system.svc.cluster.local", "extensionManager: hostname")
check(fqdn["port"] in [p["port"] for p in service["spec"]["ports"]], "extensionManager: port")

# Workloads run without root and have resource limits.
for doc in workloads:
    pod = doc["spec"]["template"]["spec"]
    for container in pod["containers"]:
        where = f"{doc['metadata']['name']}/{container['name']}"
        resources = container.get("resources", {})
        check(resources.get("requests") and resources.get("limits"), f"{where}: no requests or limits")
        security = {**pod.get("securityContext", {}), **container.get("securityContext", {})}
        check(security.get("runAsNonRoot") is True, f"{where}: root is allowed")
        check(security.get("allowPrivilegeEscalation") is False, f"{where}: privilege escalation is allowed")

# Routes by the model field lead to Services from serving/chart.
route = one(gateway, "AIGatewayRoute")
backends = {d["metadata"]["name"]: d for d in kind(gateway, "Backend")}
services = {d["metadata"]["name"]: d for d in kind(gateway, "AIServiceBackend")}
models = []
for rule in route["spec"]["rules"]:
    header = rule["matches"][0]["headers"][0]
    check(header["name"] == "x-ai-eg-model" and header["type"] == "Exact", "route does not match on the model field")
    model = header["value"]
    models.append(model)
    check([r["name"] for r in rule["backendRefs"]] == [model], f"{model}: expected one backend without fallbacks")
    check(rule["timeouts"]["request"] == "3600s", f"{model}: the default 60 seconds is too short for CPU and long answers")
    check(services[model]["spec"]["backendRef"]["name"] == model, f"{model}: AIServiceBackend")
    endpoint = backends[model]["spec"]["endpoints"][0]["fqdn"]
    svc = one(load(f"model-{model}.yaml"), "Service")
    check(endpoint["hostname"] == f"{svc['metadata']['name']}.models.svc.cluster.local", f"{model}: Service hostname")
    check(endpoint["port"] == svc["spec"]["ports"][0]["port"], f"{model}: Service port")
check(models == ["local-chat", "local-simulator"], f"route models: {models}")

# Envoy: two replicas (005 T011), ClusterIP with a fixed name.
proxy = one(gateway, "EnvoyProxy")["spec"]["provider"]["kubernetes"]
check(proxy["envoyDeployment"]["replicas"] == 2, "expected two Envoy replicas")
check(proxy["envoyPDB"] == {"minAvailable": 1}, "expected a disruption budget of one")
envoy_service = proxy["envoyService"]
check(envoy_service["type"] == "ClusterIP", "the Envoy Service must be ClusterIP")
listener = one(gateway, "Gateway")["spec"]["listeners"][0]
check(listener["port"] >= 1024, "a privileged listener port is remapped and the policy would miss it")
extproc = one(gateway, "GatewayConfig")
annotations = one(gateway, "Gateway")["metadata"]["annotations"]
check(annotations["aigateway.envoyproxy.io/gateway-config"] == extproc["metadata"]["name"], "GatewayConfig is not attached")

# External access only in local.
check(not kind(default, "HTTPRoute") and not kind(default, "CiliumNetworkPolicy"), "external access must be off without a profile")
external = one(gateway, "HTTPRoute")["spec"]
check(external["parentRefs"][0] == {"name": "platform", "namespace": "ingress", "sectionName": "https"}, "parentRefs")
check(external["hostnames"] == ["chat.localhost"], "external hostname")
backend = external["rules"][0]["backendRefs"][0]
check(backend == {"name": envoy_service["name"], "port": listener["port"]}, "HTTPRoute does not point to the Envoy Service")
cilium = one(gateway, "CiliumNetworkPolicy")["spec"]
check(cilium["ingress"][0]["fromEntities"] == ["ingress"], "ingress from the Cilium gateway")
check(cilium["ingress"][0]["toPorts"][0]["ports"] == [{"port": str(listener["port"]), "protocol": "TCP"}], "ingress port")

# Network: every pod has a policy, Envoy reaches the model namespace on 8000.
policies = {d["metadata"]["name"]: d["spec"] for d in kind(platform + gateway, "NetworkPolicy")}
check(sorted(policies) == ["ai-gateway-controller", "certgen", "envoy-gateway", "envoy-models", "envoy-models-metrics"], f"policies: {sorted(policies)}")
for name, spec in policies.items():
    check(spec["policyTypes"] == ["Ingress", "Egress"], f"{name}: both directions must be restricted")
    check(spec["podSelector"].get("matchLabels"), f"{name}: empty podSelector")
    selector = spec["podSelector"].get("matchLabels", {}).items()
    labels = [d["spec"]["template"]["metadata"]["labels"].items() for d in workloads]
    check(name.startswith("envoy-models") or any(selector <= pod for pod in labels), f"{name}: no pod with these labels")
targets = [
    (peer["namespaceSelector"]["matchLabels"]["kubernetes.io/metadata.name"], port["port"])
    for rule in policies["envoy-models"]["egress"]
    for peer in rule["to"]
    if "namespaceSelector" in peer
    for port in rule["ports"]
]
check(("models", 8000) in targets, "Envoy cannot reach the models")

# Metrics: only Prometheus reaches the extProc admin port, through a headless Service.
envoy_labels = {"gateway.envoyproxy.io/owning-gateway-name": "models"}
metrics = policies["envoy-models-metrics"]
check(metrics["podSelector"]["matchLabels"] == envoy_labels, "metrics policy selector")
check(metrics["ingress"] == [{
    "from": [{
        "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "monitoring"}},
        "podSelector": {"matchLabels": {"app.kubernetes.io/name": "prometheus"}},
    }],
    "ports": [{"protocol": "TCP", "port": 1064}],
}], "metrics ingress is wider than Prometheus on 1064")
check(metrics.get("egress") is None and metrics["policyTypes"] == ["Ingress", "Egress"], "metrics policy egress")
headless = next((d for d in kind(platform, "Service") if d["metadata"]["name"] == "model-gateway-metrics"), None)
check(headless, "no metrics Service")
check(headless["spec"]["clusterIP"] == "None" and headless["spec"]["selector"] == envoy_labels, "metrics Service")
check([p["port"] for p in headless["spec"]["ports"]] == [1064], "metrics Service port")

# Schemas from CRDs: unknown fields are rejected.
def strict(schema):
    if isinstance(schema, dict):
        if schema.get("x-kubernetes-int-or-string"):
            return {"anyOf": [{"type": "integer"}, {"type": "string"}]}
        result = {k: strict(v) for k, v in schema.items() if k not in ("properties", "items", "additionalProperties")}
        if "properties" in schema:
            result["properties"] = {k: strict(v) for k, v in schema["properties"].items()}
            if not schema.get("x-kubernetes-preserve-unknown-fields"):
                result["additionalProperties"] = False
        if "items" in schema:
            result["items"] = strict(schema["items"])
        if isinstance(schema.get("additionalProperties"), dict):
            result["additionalProperties"] = strict(schema["additionalProperties"])
        return result
    return schema


for crd in crds + kind(load("gateway-api.yaml"), "CustomResourceDefinition"):
    for version in crd["spec"]["versions"]:
        schema = strict(version["schema"]["openAPIV3Schema"])
        schema["properties"]["metadata"] = {"type": "object"}
        name = f"{crd['spec']['names']['kind'].lower()}-{crd['spec']['group']}-{version['name']}.json"
        (work / "schemas" / name).write_text(json.dumps(schema))
(work / "workloads.yaml").write_text(yaml.safe_dump_all(workloads))
EOF

schema="$work/schemas/{{.ResourceKind}}-{{.Group}}-{{.ResourceAPIVersion}}.json"
kubeconform -strict -summary -schema-location default -schema-location "$schema" \
  -skip CustomResourceDefinition,CiliumNetworkPolicy,Certificate,Issuer "$work/platform.yaml" "$work/gateway.yaml" "$work/file-limits.yaml"

# The image policy checks every workload.
policy=policies/images/public-images.yaml
kyverno apply "$policy" --resource "$work/workloads.yaml" >"$work/allowed.log" 2>&1 ||
  fail "images rejected: $(cat "$work/allowed.log")"
grep -Eq 'pass: [1-9][0-9]*, fail: 0, warn: 0, error: 0, skip: 0' "$work/allowed.log" ||
  fail "the image policy checked no images: $(cat "$work/allowed.log")"

echo "PASS: Agent Router"
