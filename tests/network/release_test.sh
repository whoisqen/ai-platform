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
assert ingress_peers("--set", "auth.enabled=false") == [tests], \
    "without the token check or the opt-in the gateway must admit exactly the model-tests jobs"
assert ingress_peers("-f", "apps/gateway/chart/values-local.yaml") == [tests, chat], \
    "local opts the chat in without the token check"
print("PASS: the gateway admits the model-tests jobs and the chat only with the token check or the opt-in")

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
