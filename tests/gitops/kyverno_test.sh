#!/usr/bin/env bash
# Checks the Kyverno chart without a cluster; needs network for the chart, PyYAML and Kubernetes schemas.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/../.."

fail() {
  echo "FAIL: $*" >&2
  exit 1
}

chart=platform/security/kyverno
for file in "$chart"/{Chart.yaml,Chart.lock,values.yaml,network-policy.yaml,README.md,templates/network-policy.yaml}; do
  [[ -f "$file" ]] || fail "$file: missing service file"
done

version=3.10.0
sha256=55961392dc0821eb367323f0e9585c061dd4407ef7ada921bd56ea1642c2a301
repo=https://kyverno.github.io/kyverno/
for file in Chart.yaml Chart.lock; do
  grep -Eq "^ *(- )?version: $version\$" "$chart/$file" || fail "$file: chart version is not $version"
done

# The cluster engine and the CLI that tests the policies must be the same release.
cli="$(sed -n 's/^kyverno = "\(.*\)"$/\1/p' mise.toml)"
[[ -n "$cli" ]] || fail "no kyverno version in mise.toml"
kube="$(sed -n 's/^kubernetes_version=//p' scripts/local/up.sh)"
[[ -n "$kube" ]] || fail "no Kubernetes version in scripts/local/up.sh"

mkdir -p .local
work="$(mktemp -d "$PWD/.local/kyverno-test.XXXXXX")"
trap 'rm -rf "$work"' EXIT
cp -R "$chart" "$work/chart"
rm -rf "$work/chart/charts"
mkdir "$work/chart/charts"
helm pull kyverno --repo "$repo" --version "$version" --destination "$work/chart/charts" >/dev/null
echo "$sha256  $work/chart/charts/kyverno-$version.tgz" | sha256sum --check --quiet || fail "chart archive changed"

venv=.local/venv-kyverno
python3 -m venv "$venv"
"$venv/bin/pip" install -q --require-hashes -r observability/alerts/tests/requirements.txt

out="$work/rendered.yaml"
helm template kyverno "$work/chart" --namespace kyverno --include-crds --kube-version "$kube" >"$out"
kubeconform -strict -summary -kubernetes-version "$kube" -skip CustomResourceDefinition "$out" ||
  fail "Kubernetes $kube schemas"

"$venv/bin/python" -B - "$out" "$work" "$cli" <<'PY'
import pathlib, re, sys, yaml

docs = [d for d in yaml.safe_load_all(open(sys.argv[1])) if d]
work = pathlib.Path(sys.argv[2])
app_version = "v" + sys.argv[3]
errors = []


def check(ok, message):
    if not ok:
        errors.append(message)


def of(*kinds):
    return [d for d in docs if d["kind"] in kinds]


def name(d):
    return d["metadata"]["name"]


def hook(d):
    return d["metadata"].get("annotations", {}).get("helm.sh/hook")


def pod_template(d):
    if d["kind"] == "Pod":
        return d
    return d["spec"]["template"]


workloads = of("Deployment", "StatefulSet", "DaemonSet", "Job", "CronJob", "Pod")
installed = [d for d in workloads if hook(d) != "test"]
check(
    sorted((d["kind"], name(d)) for d in installed)
    == [
        ("Deployment", "kyverno-admission-controller"),
        ("Job", "kyverno-rm-webhooks"),
        ("Job", "kyverno-scale-to-zero"),
    ],
    f"unexpected workloads: {[(d['kind'], name(d)) for d in installed]}",
)

image = re.compile(
    r"ghcr\.io/kyverno/(kyverno|kyvernopre|readiness-checker):"
    + re.escape(app_version)
    + r"@sha256:[0-9a-f]{64}"
)
for d in workloads:
    spec = pod_template(d)["spec"]
    pod_security = spec.get("securityContext") or {}
    check(not spec.get("hostNetwork"), f"{name(d)}: host network")
    check(not any("hostPath" in v for v in spec.get("volumes", [])), f"{name(d)}: hostPath")
    for c in spec.get("initContainers", []) + spec["containers"]:
        where = f"{name(d)}/{c['name']}"
        check(image.fullmatch(c["image"]), f"{where}: image is not pinned on ghcr.io: {c['image']}")
        security = c.get("securityContext") or {}
        check(security.get("runAsNonRoot", pod_security.get("runAsNonRoot")), f"{where}: may run as root")
        check(security.get("readOnlyRootFilesystem"), f"{where}: writable root filesystem")
        check(security.get("allowPrivilegeEscalation") is False, f"{where}: privilege escalation")
        check(not security.get("privileged"), f"{where}: privileged")
        check(security.get("capabilities", {}).get("drop") == ["ALL"], f"{where}: capabilities are kept")
        check(security.get("seccompProfile", {}).get("type") == "RuntimeDefault", f"{where}: no seccomp profile")
        for kind in ("requests", "limits"):
            values = c.get("resources", {}).get(kind, {})
            check({"cpu", "memory"} <= set(values), f"{where}: {kind} without cpu or memory")

admission = next((d for d in of("Deployment") if name(d) == "kyverno-admission-controller"), None)
if admission:
    check(admission["spec"].get("replicas") in (1, None), "admission controller: more than one replica")
    args = [a for c in admission["spec"]["template"]["spec"]["containers"] for a in c.get("args", [])]
    for flag in (
        "--admissionReports=false",
        "--forceFailurePolicyIgnore=false",
        "--enablePolicyException=true",
        "--exceptionNamespace=kyverno",
        "--generateValidatingAdmissionPolicy=false",
    ):
        check(flag in args, f"admission controller: no flag {flag}")

# Only the admission controller has an identity and rights.
check(
    [name(d) for d in of("ServiceAccount") if hook(d) != "test"] == ["kyverno-admission-controller"],
    f"unexpected ServiceAccounts: {[name(d) for d in of('ServiceAccount')]}",
)
for d in of("ClusterRole", "ClusterRoleBinding", "Role", "RoleBinding"):
    labels = d["metadata"].get("labels", {})
    check(
        not any(k.startswith("rbac.authorization.k8s.io/aggregate-to-") for k in labels),
        f"{name(d)}: rights are added to the default roles",
    )
    for subject in d.get("subjects", []):
        check(subject["name"] == "kyverno-admission-controller", f"{name(d)}: bound to {subject['name']}")
for d in of("ClusterRole", "Role"):
    for rule in d.get("rules") or []:
        if d["kind"] == "ClusterRole":
            check("secrets" not in rule.get("resources", []), f"{name(d)}: secrets of the whole cluster")
        check(
            not ("*" in rule.get("apiGroups", []) and "*" in rule.get("resources", [])),
            f"{name(d)}: rights on every resource",
        )
for d in of("ClusterRoleBinding"):
    check(d["roleRef"]["name"] not in ("cluster-admin", "admin", "edit"), f"{name(d)}: broad role")
check(not of("Secret"), "the render contains a Secret")

# Policy CRDs outlive the release: deleting one deletes its policies; the crds subchart cannot take extra annotations.
crds = {name(d): d for d in of("CustomResourceDefinition")}
kept = [n for n in crds if n.endswith((".policies.kyverno.io", ".kyverno.io")) and "polic" in n.split(".")[0]]
check(len(kept) == 16, f"expected 16 policy CRDs, got {len(kept)}")
for crd_name in kept:
    crd = crds[crd_name]
    annotations = crd["metadata"].get("annotations", {})
    check(annotations.get("helm.sh/resource-policy") == "keep", f"{crd_name}: not protected from uninstall")
policies = [
    d
    for path in sorted(pathlib.Path("policies/images").glob("*.yaml"))
    for d in yaml.safe_load_all(open(path))
    if d
]
check(len(policies) == 2, "expected two image policies")
for policy in policies:
    group, version = policy["apiVersion"].split("/")
    plural = policy["kind"].lower().removesuffix("y") + "ies"
    crd = crds.get(f"{plural}.{group}")
    check(
        crd and any(v["name"] == version and v["served"] for v in crd["spec"]["versions"]),
        f"{policy['kind']} {version} is not served by the chart CRDs",
    )

config = next(d for d in of("ConfigMap") if name(d) == "kyverno")
webhooks = yaml.safe_load(config["data"]["webhooks"])
excluded = {
    v
    for e in webhooks["namespaceSelector"]["matchExpressions"]
    if e["key"] == "kubernetes.io/metadata.name" and e["operator"] == "NotIn"
    for v in e["values"]
}
check(excluded == {"kube-system", "kyverno"}, f"namespaces outside admission: {sorted(excluded)}")

filtered = set(re.findall(r"\[\*/\*,([^,\]]+),\*\]", config["data"]["resourceFilters"]))
check(filtered == {"kube-system", "kyverno"}, f"namespaces filtered out of policies: {sorted(filtered)}")

network = of("NetworkPolicy")
check(len(network) == 2, f"expected 2 NetworkPolicies, got {len(network)}")


def selects(policy, pod):
    labels = pod_template(pod)["metadata"].get("labels", {})
    return all(labels.get(k) == v for k, v in policy["spec"]["podSelector"]["matchLabels"].items())


for d in installed:
    matched = [p for p in network if selects(p, d)]
    check(len(matched) == 1, f"{name(d)}: {len(matched)} NetworkPolicies instead of one")
for p in network:
    check(sorted(p["spec"]["policyTypes"]) == ["Egress", "Ingress"], f"{name(p)}: one direction is open")
    check(p["spec"]["podSelector"].get("matchLabels"), f"{name(p)}: selects every pod")
    for rule in p["spec"].get("egress", []):
        ports = [port["port"] for port in rule.get("ports", [])]
        check(ports, f"{name(p)}: egress on every port")
        if 443 in ports:
            blocks = [t.get("ipBlock", {}) for t in rule.get("to", [])]
            check(
                blocks and all("10.0.0.0/8" in b.get("except", []) for b in blocks),
                f"{name(p)}: port 443 reaches private networks",
            )

(work / "workloads.yaml").write_text(yaml.safe_dump_all(workloads))
(work / "count").write_text(str(len(workloads)))
for error in errors:
    print(f"FAIL: {error}", file=sys.stderr)
sys.exit(1 if errors else 0)
PY

# The platform image policy admits every Kyverno pod and rejects a reference by tag.
policy=policies/images/public-images.yaml
count="$(cat "$work/count")"
kyverno apply "$policy" --resource "$work/workloads.yaml" >"$work/allowed.log" 2>&1 ||
  fail "images rejected: $(cat "$work/allowed.log")"
grep -Eq "pass: $count, fail: 0, warn: 0, error: 0, skip: 0" "$work/allowed.log" ||
  fail "image policy did not check all $count workloads: $(cat "$work/allowed.log")"
sed -E 's/@sha256:[0-9a-f]{64}//' "$work/workloads.yaml" >"$work/tag-only.yaml"
if kyverno apply "$policy" --resource "$work/tag-only.yaml" >"$work/denied.log" 2>&1; then
  fail "image without a digest is not rejected"
fi
grep -Eq 'fail: [1-9]' "$work/denied.log" || fail "not rejected by the policy: $(cat "$work/denied.log")"

echo "PASS: Kyverno"
