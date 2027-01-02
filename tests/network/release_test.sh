#!/usr/bin/env bash
# Allowed and forbidden directions of the release jobs; AIP_LIVE=1 also probes them on a live cluster.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/../.."

fail() {
  echo "FAIL: $*" >&2
  exit 1
}

python3 -B - <<'PY'
import pathlib
import subprocess

import yaml

for name in ("model-release", "model-tests"):
    path = pathlib.Path("platform/automation") / name / "network-policy.yaml"
    docs = [d for d in yaml.safe_load_all(path.read_text(encoding="utf-8")) if d]
    policies = [d for d in docs if d["kind"] == "NetworkPolicy"]
    (deny,) = [d for d in policies if d["spec"]["podSelector"] == {}]
    assert deny["spec"]["policyTypes"] == ["Ingress", "Egress"], f"{name}: no default deny"
    assert not deny["spec"].get("ingress") and not deny["spec"].get("egress"), f"{name}: default deny has rules"
    for policy in policies:
        # only the judge takes connections; its rules are compared exactly below
        if policy["metadata"]["name"] != "model-judge":
            assert not policy["spec"].get("ingress"), f"{name}: the jobs take no incoming connections"
        for rule in policy["spec"].get("egress", []):
            assert rule.get("to") and rule.get("ports"), f"{name}: egress without a destination or a port"
    names = set()
    for policy in (d for d in docs if d["kind"] == "CiliumNetworkPolicy"):
        for rule in policy["spec"]["egress"]:
            assert "world" not in rule.get("toEntities", []), f"{name}: the whole internet is open"
            for target in rule.get("toFQDNs", []):
                assert set(target) == {"matchName"}, f"{name}: a wildcard name"
                names.add(target["matchName"])
    assert names <= {"api.github.com", "codeload.github.com", "pypi.org", "files.pythonhosted.org"}, f"{name}: unexpected host {names}"
    print(f"PASS: {name} network policy")

def load(path):
    return [d for d in yaml.safe_load_all(pathlib.Path(path).read_text(encoding="utf-8")) if d]


TESTS = "platform/automation/model-tests"
JUDGE = {"app.kubernetes.io/name": "model-judge"}
policies = {d["metadata"]["name"]: d["spec"] for d in load(f"{TESTS}/network-policy.yaml") if d["kind"] == "NetworkPolicy"}
port = [{"protocol": "TCP", "port": 8000}]
assert {"to": [{"podSelector": {"matchLabels": JUDGE}}], "ports": port} in policies["model-tests"]["egress"], \
    "the test jobs cannot reach the judge"
assert {"to": [{"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "models"}},
                "podSelector": {"matchLabels": {"app.kubernetes.io/name": "model-server"}}}],
        "ports": port} in policies["model-tests"]["egress"], "the test jobs cannot reach a candidate"
judge = policies["model-judge"]
assert judge["podSelector"] == {"matchLabels": JUDGE} and judge["policyTypes"] == ["Ingress", "Egress"]
assert judge["ingress"] == [{"from": [{"podSelector": {"matchLabels": {"ai-platform/job": "model-tests"}}}], "ports": port}], \
    "only the test jobs may call the judge"
assert not judge.get("egress"), "the judge needs no outgoing connection"
print("PASS: the judge is reached only by the test jobs and reaches nothing")

objects = load(f"{TESTS}/judge.yaml")
assert sorted((o["kind"], o["metadata"]["name"], o["metadata"]["namespace"]) for o in objects) == [
    ("Deployment", "model-judge", "model-tests"), ("Service", "model-judge", "model-tests")]
deployment, service = sorted(objects, key=lambda o: o["kind"])
labels = deployment["spec"]["template"]["metadata"]["labels"]
assert labels["ai-platform/job"] == "model-judge" and labels.items() >= JUDGE.items(), "a judge labelled as a test job"
assert service["spec"]["selector"] == JUDGE and service["spec"]["ports"] == [{"name": "http", "port": 8000, "targetPort": "http"}]
pod = deployment["spec"]["template"]["spec"]
assert pod["priorityClassName"] == "model-premerge", "the judge could preempt a working model"
assert pod["automountServiceAccountToken"] is False and pod["securityContext"]["runAsNonRoot"] is True
# a time-sliced card shared with a model server could run out of memory
(term,) = pod["affinity"]["podAntiAffinity"]["requiredDuringSchedulingIgnoredDuringExecution"]
assert term["namespaceSelector"] == {"matchLabels": {"kubernetes.io/metadata.name": "models"}}
chart = yaml.safe_load(pathlib.Path("serving/chart/values.yaml").read_text(encoding="utf-8"))["images"]
(container,) = pod["containers"]
(check,) = pod["initContainers"]
assert (container["image"], check["image"]) == (chart["vllm"], chart["weightsCheck"]), "images differ from serving/chart"
for item in (container, check):
    assert item["securityContext"] == {"allowPrivilegeEscalation": False, "readOnlyRootFilesystem": True,
                                       "capabilities": {"drop": ["ALL"]}}
    assert set(item["resources"]["limits"]) >= {"cpu", "memory"}
assert container["resources"]["limits"]["nvidia.com/gpu"] == 1
assert "readinessProbe" in container
args = container["args"]
assert "--no-enable-log-requests" in args and "--enable-log-requests" not in args
assert args[args.index("--served-model-name") + 1] == "google/gemma-4-31B-it"
env = {e["name"]: e["value"] for e in container["env"]}
assert env["HF_HUB_OFFLINE"] == env["TRANSFORMERS_OFFLINE"] == "1"
(mount,) = [m for m in container["volumeMounts"] if m["name"] == "weights"]
assert mount["readOnly"] and mount["subPath"] == "model-judge/842da3794eaa0b77d5f08bae87a17459d91ff475"
(weights,) = [v for v in pod["volumes"] if v["name"] == "weights"]
assert weights["persistentVolumeClaim"] == {"claimName": "judge-weights", "readOnly": True}
print("PASS: the judge manifest")

documents = load(f"{TESTS}/workflow.yaml")
(template,) = [d for d in documents if d["kind"] == "WorkflowTemplate"]
spec = template["spec"]
assert spec["synchronization"] == {"mutexes": [{"name": "model-judge"}]}, "two runs would share one judge"
assert yaml.safe_load(spec["podSpecPatch"]) == {"terminationGracePeriodSeconds": 90}
source = spec["templates"][0]["script"]["source"]
assert '"scripts/models/judge_server.py", "platform/automation/model-tests/judge.yaml", "--"' in source
roles = {d["metadata"]["name"]: d for d in documents if d["kind"] == "Role"}
assert sorted((g, r, tuple(sorted(rule["verbs"]))) for rule in roles["model-judge"]["rules"]
              for g in rule["apiGroups"] for r in rule["resources"]) == [
    ("", "services", ("create", "delete")), ("apps", "deployments", ("create", "delete", "get"))]
(binding,) = [d for d in documents if d["kind"] == "RoleBinding" and d["roleRef"]["name"] == "model-judge"]
assert {"kind": "ServiceAccount", "name": "model-tests", "namespace": "model-tests"} in binding["subjects"]
print("PASS: the model tests run behind the judge")

documents = load(f"{TESTS}/premerge.yaml")
(cron,) = [d for d in documents if d["kind"] == "CronWorkflow"]
spec = cron["spec"]["workflowSpec"]
assert spec["synchronization"] == {"mutexes": [{"name": "model-judge"}]}, "the check would share the judge with a test run"
assert yaml.safe_load(spec["podSpecPatch"]) == {"terminationGracePeriodSeconds": 90}
evaluate = {p["name"]: p.get("value") for p in spec["arguments"]["parameters"]}["evaluate"]
assert evaluate.split() == ["python3", "-B", "scripts/models/judge_server.py", f"{TESTS}/judge.yaml", "--",
                            "python3", "-B", "scripts/models/evaluate.py"]
(poll,) = spec["templates"]
script = poll["script"]
assert '"--needed-gpus", "2", "--evaluate"' in script["source"], "the judge and the candidate need a GPU each"
assert script["envFrom"] == [{"secretRef": {"name": "model-tests-assistant", "optional": True}}]
(helm,) = poll["initContainers"]
assert helm["image"].startswith("docker.io/alpine/helm:4.3.3@sha256:")
assert helm["securityContext"] == {"runAsNonRoot": True, "runAsUser": 65532, "allowPrivilegeEscalation": False,
                                   "readOnlyRootFilesystem": True, "capabilities": {"drop": ["ALL"]}}
assert set(helm["resources"]["limits"]) == {"cpu", "memory"}
env = {e["name"]: e.get("value") for e in script["env"]}
assert env["PATH"].split(":")[0] == "/tools"
assert {"name": "tools", "mountPath": "/tools", "readOnly": True} in script["volumeMounts"]


def grants(role):
    return sorted((g, r, tuple(sorted(rule["verbs"]))) for rule in role["rules"] for g in rule["apiGroups"] for r in rule["resources"])


roles = {(d["metadata"]["namespace"], d["metadata"]["name"]): d for d in documents if d["kind"] == "Role"}
assert grants(roles["models", "model-premerge"]) == [
    ("", "services", ("create", "delete")), ("apps", "deployments", ("create", "delete", "get")),
    ("networking.k8s.io", "networkpolicies", ("create", "delete"))]
account = {"kind": "ServiceAccount", "name": "model-premerge", "namespace": "model-tests"}
(binding,) = [d for d in documents if d["kind"] == "RoleBinding" and d["metadata"]["namespace"] == "models"]
assert binding["roleRef"]["name"] == "model-premerge" and binding["subjects"] == [account]
(judge_binding,) = [d for d in load(f"{TESTS}/workflow.yaml") if d["kind"] == "RoleBinding" and d["roleRef"]["name"] == "model-judge"]
assert account in judge_binding["subjects"], "the check cannot start the judge"
print("PASS: the pre-merge check runs the evaluation behind the judge")

# The model test jobs are always admitted to the gateway; the chat only with the token check.
def caller(namespace, label, value):
    return {"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": namespace}},
            "podSelector": {"matchLabels": {label: value}}}


def ingress_peers(*values):
    command = ["helm", "template", "gateway", "apps/gateway/chart", "-n", "envoy-gateway-system",
               "-f", "apps/gateway/routes.yaml", *values]
    rendered = subprocess.run(command, check=True, capture_output=True, text=True).stdout
    (policy,) = [d for d in yaml.safe_load_all(rendered)
                 if d and d["kind"] == "NetworkPolicy" and d["metadata"]["name"] == "envoy-models"]
    peers = []
    for rule in policy["spec"]["ingress"]:
        assert set(rule) == {"from", "ports"} and rule["ports"] == [{"protocol": "TCP", "port": 8080}], "gateway: TCP 8080 only"
        assert rule["from"], "gateway: a rule without a source admits everyone"
        peers += rule["from"]
    return peers


tests = caller("model-tests", "ai-platform/job", "model-tests")
chat = caller("librechat", "app.kubernetes.io/name", "librechat")
assert ingress_peers() == [tests, chat], "the gateway must admit exactly the model-tests jobs and the chat"
assert ingress_peers("-f", "apps/gateway/chart/values-local.yaml") == [tests], \
    "without the token check the gateway must admit exactly the model-tests jobs"
print("PASS: the gateway admits the model-tests jobs and, with the token check, the chat")

prometheus = pathlib.Path("platform/monitoring/prometheus/network-policy.yaml").read_text(encoding="utf-8")
(policy,) = [d for d in yaml.safe_load_all(prometheus) if d and d["metadata"]["name"] == "prometheus"]
peers = [p for rule in policy["spec"]["ingress"] for p in rule["from"]]
assert {
    "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "model-release"}},
    "podSelector": {"matchLabels": {"ai-platform/job": "model-release"}},
} in peers, "prometheus does not admit the canary watch"
print("PASS: prometheus admits the canary watch")
PY

[[ ${AIP_LIVE:-} == 1 ]] || { echo "SKIP: live probes need AIP_LIVE=1"; exit 0; }

probe() { # url
  kubectl -n model-tests run "probe-$RANDOM" --rm -i --restart=Never --quiet --labels=ai-platform/job=model-tests \
    --image=docker.io/library/busybox:1.38.0-musl@sha256:d08c8fa1bd2ff48a2e28bab531d5076edf66eed42730a526557206210ebe529c \
    --overrides='{"spec":{"securityContext":{"runAsNonRoot":true,"runAsUser":65534,"seccompProfile":{"type":"RuntimeDefault"}}}}' \
    -- wget -q -T 5 -O /dev/null "$1"
}

gateway="$(kubectl -n envoy-gateway-system get service models -o name)" || fail "the model gateway is not running"
echo "gateway: $gateway"
probe http://models.envoy-gateway-system.svc:8080/v1/models || fail "allowed: the gateway is not reachable"
! probe http://local-simulator.models.svc:8000/v1/models || fail "forbidden: a model server is reachable directly"
echo "PASS: live release network"
