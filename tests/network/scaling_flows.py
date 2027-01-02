#!/usr/bin/env python3
"""Directions of the stage 006 services, checked in the policy files and, with AIP_STANDINS=1, on a throwaway cluster."""

import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import time

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "network"))
from default_deny_test import names_namespace, selects  # noqa: E402

NAME = "app.kubernetes.io/name"
AUTOSCALER_CHART = ROOT / "platform" / "gpu" / "cluster-autoscaler"
IMAGE = "docker.io/library/busybox:1.38.0-musl@sha256:d08c8fa1bd2ff48a2e28bab531d5076edf66eed42730a526557206210ebe529c"

# pods that exist in the check: namespace and labels
PODS = {
    "keda-operator": ("keda", {"app": "keda-operator"}),
    "keda-apiserver": ("keda", {"app": "keda-operator-metrics-apiserver"}),
    "keda-other": ("keda", {}),
    "prometheus": ("monitoring", {NAME: "prometheus"}),
    "monitoring-other": ("monitoring", {}),
    "autoscaler": ("cluster-autoscaler", {NAME: "cluster-autoscaler"}),
    "kwok": ("cluster-autoscaler", {NAME: "kwok-controller"}),
    "adapter": ("cluster-autoscaler", {NAME: "nebius-autoscaler"}),
    "autoscaler-other": ("cluster-autoscaler", {}),
    "argo-server": ("night-shift", {NAME: "argo-workflows-server"}),
    "argo-controller": ("night-shift", {NAME: "argo-workflows-workflow-controller"}),
    "night-run": ("night-shift", {}),
    "keycloak": ("keycloak", {NAME: "keycloak"}),
    "simulator": ("models", {NAME: "model-server", "app.kubernetes.io/instance": "local-simulator"}),
}
ALLOWED = [
    ("keda-operator", "prometheus", 9090),
    ("prometheus", "keda-operator", 8080),
    ("keda-apiserver", "keda-operator", 9666),
    ("prometheus", "simulator", 8000),
    ("prometheus", "autoscaler", 8085),
    ("autoscaler", "adapter", 8086),
    ("argo-server", "keycloak", 8080),
]
FORBIDDEN = [
    ("keda-operator", "simulator", 8000),
    ("keda-apiserver", "prometheus", 9090),
    ("keda-other", "prometheus", 9090),
    ("monitoring-other", "autoscaler", 8085),
    ("autoscaler-other", "adapter", 8086),
    ("autoscaler", "prometheus", 9090),
    ("kwok", "prometheus", 9090),
    ("argo-controller", "keycloak", 8080),
    ("night-run", "keycloak", 8080),
    ("night-run", "simulator", 8000),
    ("keda-operator", "adapter", 8086),
    ("adapter", "prometheus", 9090),
    ("adapter", "simulator", 8000),
    ("adapter", "autoscaler", 8085),
]
# API hosts that the pinned gosdk calls: the compute service and the exchange of the service account key
NEBIUS_HOSTS = {"compute.api.nebius.cloud", "tokens.iam.api.nebius.cloud"}


def fail(message):
    sys.exit(f"FAIL: {message}")


def documents(text):
    return [d for d in yaml.safe_load_all(text) if d]


def helm(*args):
    return subprocess.run(["helm", "template", *args], check=True, capture_output=True, encoding="utf-8").stdout


def autoscaler_policies():
    """Own templates of the wrapper chart with the adapter of prod and KWOK of local; the dependency is left out."""
    with tempfile.TemporaryDirectory() as directory:
        chart = pathlib.Path(directory) / "chart"
        shutil.copytree(AUTOSCALER_CHART, chart, ignore=shutil.ignore_patterns("charts", "Chart.lock"))
        meta = yaml.safe_load((chart / "Chart.yaml").read_text(encoding="utf-8"))
        meta.pop("dependencies", None)
        (chart / "Chart.yaml").write_text(yaml.safe_dump(meta), encoding="utf-8")
        values = ["-f", str(chart / "values.yaml"), "--set", "adapter.enabled=true,kwok.enabled=true",
                  "--set", "adapter.service=nebius-autoscaler,adapter.port=8086"]
        return documents(helm("cluster-autoscaler", str(chart), "--namespace", "cluster-autoscaler", *values))


def check_adapter_egress(rendered):
    """The adapter leaves the cluster only for DNS and the two Nebius API hosts."""
    found = [d for d in rendered if d["kind"] == "CiliumNetworkPolicy"]
    if len(found) != 1 or found[0]["spec"]["endpointSelector"] != {"matchLabels": {NAME: "nebius-autoscaler"}}:
        fail("the adapter needs exactly one Cilium policy for its own pods")
    spec = found[0]["spec"]
    if set(spec) != {"endpointSelector", "egress"}:
        fail("the adapter Cilium policy holds only egress rules")
    names = []
    for rule in spec["egress"]:
        ports = [p["port"] for entry in rule["toPorts"] for p in entry["ports"]]
        if set(rule) == {"toEndpoints", "toPorts"}:
            dns = {"k8s:io.kubernetes.pod.namespace": "kube-system", "k8s-app": "kube-dns"}
            if rule["toEndpoints"] != [{"matchLabels": dns}] or ports != ["53"]:
                fail("the adapter reaches a pod other than DNS")
        elif set(rule) == {"toFQDNs", "toPorts"} and ports == ["443"]:
            names += [target.get("matchName") for target in rule["toFQDNs"]]
        else:
            fail(f"unexpected egress rule of the adapter: {sorted(rule)}")
    if sorted(names) != sorted(NEBIUS_HOSTS):
        fail(f"the adapter reaches {names}, expected {sorted(NEBIUS_HOSTS)}")
    print("PASS: the adapter reaches only DNS and the Nebius API")


def policies():
    """Every NetworkPolicy of the stage services, each with its namespace set."""
    found = []

    def add(namespace, items):
        for item in items:
            if item["kind"] == "NetworkPolicy":
                item["metadata"].setdefault("namespace", namespace)
                found.append(item)

    for path, namespace in (("platform/gpu/keda", "keda"), ("platform/monitoring/prometheus", "monitoring"),
                            ("platform/security/keycloak", "keycloak"), ("platform/automation/argo-workflows", "night-shift"),
                            ("platform/automation/night-shift", "night-shift")):
        add(namespace, documents((ROOT / path / "network-policy.yaml").read_text(encoding="utf-8")))
    add("cluster-autoscaler", autoscaler_policies())
    add("models", documents(helm("local-simulator", str(ROOT / "serving" / "chart"), "--namespace", "models",
                                 "-f", str(ROOT / "serving" / "catalog" / "local" / "local-simulator.yaml"),
                                 "--set", "autoscaling.enabled=true", "--show-only", "templates/network-policy.yaml")))
    return found


def permits(loaded, pod, direction, peer, port):
    """Kubernetes semantics: a pod that no policy selects for a direction is open in that direction."""
    namespace, labels = PODS[pod]
    peer_namespace, peer_labels = PODS[peer]
    selected = [p["spec"] for p in loaded if p["metadata"]["namespace"] == namespace
                and selects(p["spec"].get("podSelector"), labels) and direction.title() in p["spec"]["policyTypes"]]
    if not selected:
        return True
    key = "to" if direction == "egress" else "from"
    for spec in selected:
        for rule in spec.get(direction) or []:
            if rule.get("ports") and port not in [p["port"] for p in rule["ports"]]:
                continue
            if not rule.get(key):
                return True
            for entry in rule[key]:
                space = entry.get("namespaceSelector")
                if "ipBlock" not in entry and selects(entry.get("podSelector"), peer_labels) and (
                        names_namespace(space, namespace, peer_namespace)):
                    return True
    return False


def check_files(loaded):
    wrong = []
    for source, target, port in ALLOWED:
        if not permits(loaded, source, "egress", target, port):
            wrong.append(f"{source} -> {target}:{port} is closed on egress")
        if not permits(loaded, target, "ingress", source, port):
            wrong.append(f"{source} -> {target}:{port} is closed on ingress")
    for source, target, port in FORBIDDEN:
        if permits(loaded, source, "egress", target, port) and permits(loaded, target, "ingress", source, port):
            wrong.append(f"{source} -> {target}:{port} is open")
    for policy in loaded:
        # the policies of other stages in keycloak and postgres have their own checks
        if policy["metadata"]["namespace"] not in ("keda", "cluster-autoscaler", "night-shift"):
            continue
        name, spec = policy["metadata"]["name"], policy["spec"]
        for direction in ("ingress", "egress"):
            for rule in spec.get(direction) or []:
                ports = [p["port"] for p in rule.get("ports", [])]
                peers = rule.get("from" if direction == "ingress" else "to", [])
                if not ports:
                    wrong.append(f"{name}: a {direction} rule without ports")
                # only the API server has no selectable peer: it calls 6443 and 9443 and is called on 6443
                if not peers and ports not in ([6443], [9443]):
                    wrong.append(f"{name}: {direction} {ports} without a peer")
                if any("ipBlock" in p for p in peers):
                    wrong.append(f"{name}: address rule")
    if wrong:
        fail("; ".join(wrong))
    print(f"PASS: {len(ALLOWED)} allowed and {len(FORBIDDEN)} forbidden directions in the policy files")


def kubectl(*args, input=None, check=True):
    return subprocess.run(["kubectl", *args], input=input, check=check, capture_output=True, encoding="utf-8")


def stand_in(pod):
    """A busybox pod with the labels of the real one, listening on every port the check sends to it."""
    namespace, labels = PODS[pod]
    ports = sorted({port for _, target, port in ALLOWED + FORBIDDEN if target == pod})
    script = "".join(f"httpd -p {port} -h /tmp; " for port in ports) + "echo ok > /tmp/index.html; sleep 3600"
    return {"apiVersion": "v1", "kind": "Pod", "metadata": {"name": pod, "namespace": namespace, "labels": labels}, "spec": {
        "terminationGracePeriodSeconds": 0, "automountServiceAccountToken": False,
        "securityContext": {"runAsNonRoot": True, "runAsUser": 65534, "seccompProfile": {"type": "RuntimeDefault"}},
        "containers": [{"name": "stand-in", "image": IMAGE, "command": ["sh", "-c", script],
                        "securityContext": {"allowPrivilegeEscalation": False, "capabilities": {"drop": ["ALL"]}}}]}}


def reaches(source, address, port):
    namespace = PODS[source][0]
    return kubectl("-n", namespace, "exec", source, "--", "wget", "-q", "-T", "3", "-O", "/dev/null",
                   f"http://{address}:{port}/index.html", check=False).returncode == 0


def check_cluster(loaded):
    namespaces = sorted({namespace for namespace, _ in PODS.values()})
    existing = {i["metadata"]["name"] for i in json.loads(kubectl("get", "namespaces", "-o", "json").stdout)["items"]}
    # stand-ins next to real services would prove nothing and their removal would delete the services
    if existing & set(namespaces):
        fail(f"AIP_STANDINS needs a throwaway cluster, these namespaces exist: {sorted(existing & set(namespaces))}")
    try:
        for namespace in namespaces:
            kubectl("create", "namespace", namespace)
        mine = [p for p in loaded if p["metadata"]["namespace"] in namespaces]
        kubectl("apply", "-f", "-", input=yaml.safe_dump_all(mine))
        kubectl("apply", "-f", "-", input=yaml.safe_dump_all([stand_in(pod) for pod in PODS]))
        for pod, (namespace, _) in PODS.items():
            kubectl("-n", namespace, "wait", "--for=condition=Ready", f"pod/{pod}", "--timeout=300s")
        address = {pod: kubectl("-n", ns, "get", "pod", pod, "-o", "jsonpath={.status.podIP}").stdout
                   for pod, (ns, _) in PODS.items()}
        time.sleep(10)
        for source, target, port in ALLOWED:
            if not reaches(source, address[target], port):
                fail(f"allowed direction does not work: {source} -> {target}:{port}")
            print(f"PASS: allowed {source} -> {target}:{port}")
        for source, target, port in FORBIDDEN:
            # the port answers to the pod itself, so a refusal comes from the policy
            if not reaches(target, "127.0.0.1", port):
                fail(f"{target} does not listen on {port}")
            if reaches(source, address[target], port):
                fail(f"forbidden direction works: {source} -> {target}:{port}")
            print(f"PASS: forbidden {source} -> {target}:{port}")
    finally:
        kubectl("delete", "namespace", *namespaces, "--ignore-not-found", "--wait=false", check=False)


def main():
    if not shutil.which("helm"):
        fail("helm is required: two of the policies are chart templates")
    check_adapter_egress(autoscaler_policies())
    loaded = policies()
    check_files(loaded)
    if os.environ.get("AIP_STANDINS") == "1":
        check_cluster(loaded)
    else:
        print("SKIP: enforcement on a cluster needs AIP_STANDINS=1 and a throwaway cluster with network policies")


if __name__ == "__main__":
    main()
