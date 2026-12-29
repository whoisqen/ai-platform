#!/usr/bin/env bash
# Checks the GPU Operator chart without a cluster; the chart archive comes from the NVIDIA repository.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/../.."

fail() {
  echo "FAIL: $*" >&2
  exit 1
}

chart=platform/gpu/gpu-operator
for file in "$chart"/{Chart.yaml,Chart.lock,values.yaml,network-policy.yaml,README.md,templates/network-policy.yaml}; do
  [[ -f "$file" ]] || fail "$file: missing service file"
done

version=v26.7.3
sha256=506898724dc23aa55bbc9cbe6f3e28d413c20867e76715e726b6fff6ef13d4c7
repo=https://helm.ngc.nvidia.com/nvidia
for file in Chart.yaml Chart.lock; do
  grep -Eq "^ *(- )?version: $version\$" "$chart/$file" || fail "$file: chart version is not $version"
done

mkdir -p .local
work="$(mktemp -d "$PWD/.local/gpu-operator-test.XXXXXX")"
trap 'rm -rf "$work"' EXIT
cp -R "$chart" "$work/chart"
rm -rf "$work/chart/charts"
mkdir "$work/chart/charts"
helm pull gpu-operator --repo "$repo" --version "$version" --destination "$work/chart/charts" >/dev/null
echo "$sha256  $work/chart/charts/gpu-operator-$version.tgz" | sha256sum --check --quiet || fail "chart archive changed"

out="$work/rendered.yaml"
helm template gpu-operator "$work/chart" --namespace gpu-operator --kube-version 1.37.4 >"$out"

python3 -B - "$out" "$work" <<'PY'
import pathlib, re, sys, yaml

docs = [d for d in yaml.safe_load_all(open(sys.argv[1])) if d]
work = pathlib.Path(sys.argv[2])
errors = []
PINNED = re.compile(r"@sha256:[0-9a-f]{64}$")


def check(ok, message):
    if not ok:
        errors.append(message)


def kind(name):
    return {d["metadata"]["name"]: d for d in docs if d["kind"] == name}


policies = kind("ClusterPolicy")
if list(policies) != ["cluster-policy"]:
    sys.exit(f"FAIL: ClusterPolicy: {sorted(policies)}")
spec = policies["cluster-policy"]["spec"]

# Talos ships the driver and the container toolkit as system extensions.
check(spec["driver"]["enabled"] is False, "driver must be disabled")
check(spec["toolkit"]["enabled"] is False, "toolkit must be disabled")
check(spec["hostPaths"]["driverInstallDir"] == "/usr/local", "driverInstallDir for Talos")
for off in ("migManager", "vgpuDeviceManager", "vfioManager", "ccManager", "nodeStatusExporter", "sandboxDevicePlugin"):
    check(not spec.get(off, {}).get("enabled"), f"{off} must be disabled")
check(not spec.get("sandboxWorkloads", {}).get("enabled"), "sandboxWorkloads must be disabled")

# The operator creates these DaemonSets at runtime, so their images are only visible here.
images = []
for name in ("validator", "devicePlugin", "dcgmExporter", "gfd"):
    part = spec[name]
    images.append((name, f"{part['repository']}/{part['image']}:{part['version']}"))
for name, deployment in kind("Deployment").items():
    for container in deployment["spec"]["template"]["spec"]["containers"]:
        images.append((name, container["image"]))
        for env in container.get("env", []):
            if env["name"].endswith("_IMAGE"):
                images.append((env["name"], env["value"]))
for what in ("DaemonSet", "Job"):
    for name, item in kind(what).items():
        for container in item["spec"]["template"]["spec"]["containers"]:
            images.append((name, container["image"]))
for name, image in images:
    check(PINNED.search(image), f"{name}: image without digest {image}")

# Time-slicing: only a node labelled for the shared pool is sliced.
plugin = spec["devicePlugin"]
check(plugin["enabled"] is True, "devicePlugin")
check(plugin.get("config") == {"name": "device-plugin-config", "default": "exclusive"}, f"plugin config: {plugin.get('config')}")
config = kind("ConfigMap").get("device-plugin-config", {}).get("data", {})
check(set(config) == {"exclusive", "shared"}, f"plugin configs: {sorted(config)}")
if set(config) == {"exclusive", "shared"}:
    exclusive, shared = (yaml.safe_load(config[key]) for key in ("exclusive", "shared"))
    check("sharing" not in exclusive, "the default config must not share cards (DeepSeek)")
    slicing = shared.get("sharing", {}).get("timeSlicing", {})
    check(slicing.get("resources") == [{"name": "nvidia.com/gpu", "replicas": 4}], f"shared: {slicing}")
    check(slicing.get("renameByDefault") is False, "resource name must stay nvidia.com/gpu")
    check(slicing.get("failRequestsGreaterThanOne") is True, "a pod must not ask for several slices")

gpu_taint = {"key": "nvidia.com/gpu", "operator": "Exists", "effect": "NoSchedule"}
check(gpu_taint in spec["daemonsets"]["tolerations"], "operands must tolerate the GPU taint")
workers = [d for name, d in kind("DaemonSet").items() if name.endswith("worker")]
check(workers and gpu_taint in workers[0]["spec"]["template"]["spec"]["tolerations"], "NFD worker toleration")

network = kind("NetworkPolicy")
check("default-deny" in network, "no default-deny policy")
if "default-deny" in network:
    deny = network["default-deny"]["spec"]
    check(deny["podSelector"] == {} and deny["policyTypes"] == ["Ingress", "Egress"], "default-deny selector")
    check(not deny.get("ingress") and not deny.get("egress"), "default-deny must have no rules")
for name, policy in network.items():
    for rule in policy["spec"].get("ingress", []):
        check(rule.get("from") and rule.get("ports"), f"{name}: ingress without source or port")
    for rule in policy["spec"].get("egress", []):
        check(rule.get("ports"), f"{name}: egress without port")

if errors:
    sys.exit("FAIL: " + "; ".join(errors))

pods = [
    {"apiVersion": "v1", "kind": "Pod", "metadata": {"name": f"image-{number}"},
     "spec": {"containers": [{"name": "c", "image": image}]}}
    for number, image in enumerate(sorted({image for _, image in images}))
]
(work / "pods.yaml").write_text(yaml.safe_dump_all(pods))
(work / "count").write_text(str(len(pods)))
PY

# The image policy accepts every image and rejects the same image without a digest.
policy=policies/images/public-images.yaml
count="$(cat "$work/count")"
kyverno apply "$policy" --resource "$work/pods.yaml" >"$work/allowed.log" 2>&1 ||
  fail "images rejected: $(cat "$work/allowed.log")"
grep -Eq "pass: $count, fail: 0, warn: 0, error: 0, skip: 0" "$work/allowed.log" ||
  fail "the image policy did not check every image: $(cat "$work/allowed.log")"
sed -E 's/@sha256:[0-9a-f]{64}//' "$work/pods.yaml" >"$work/tag-only.yaml"
if kyverno apply "$policy" --resource "$work/tag-only.yaml" >"$work/denied.log" 2>&1; then
  fail "an image without a digest was not rejected"
fi

echo "PASS: GPU Operator"
