"""Renders the gateway chart offline and models how the gateway matches, authorizes and rewrites a request."""

import json
import pathlib
import subprocess

import yaml

REPO = pathlib.Path(__file__).resolve().parents[2]
CHART = REPO / "apps" / "gateway" / "chart"
ROUTES = REPO / "apps" / "gateway" / "routes.yaml"
MODEL_HEADER = "x-ai-eg-model"
GROUPS = json.loads((REPO / "infra" / "modules" / "keycloak" / "access.json").read_text())["groups"]


def helm(*options):
    args = ["helm", "template", "gateway", str(CHART), "--namespace", "envoy-gateway-system", "-f", str(ROUTES), *options]
    return subprocess.run(args, capture_output=True, encoding="utf-8", check=False)


def render(*options):
    result = helm(*options)
    if result.returncode:
        raise AssertionError(result.stderr)
    return [doc for doc in yaml.safe_load_all(result.stdout) if doc]


def local():
    return render("-f", str(CHART / "values-local.yaml"))


def department_headers(groups):
    """The header the gateway adds from the groups claim (../../apps/gateway/metrics.yaml)."""
    department = yaml.safe_load((REPO / "apps" / "gateway" / "metrics.yaml").read_text())["department"]
    found = [name for name in department["groups"] if name in groups]
    return {department["header"]: found[0]} if found else {}


def kind(docs, name):
    return [doc for doc in docs if doc["kind"] == name]


def rules(docs):
    return [rule for route in kind(docs, "AIGatewayRoute") for rule in route["spec"]["rules"]]


def route(docs, headers):
    """The rule with the most matching headers wins, as in Gateway API."""
    best, size = None, 0
    for rule in rules(docs):
        for match in rule["matches"]:
            wanted = match["headers"]
            if len(wanted) > size and all(headers.get(h["name"]) == h["value"] for h in wanted):
                best, size = rule, len(wanted)
    return best


CHAT = "/v1/chat/completions"


def allowed(docs, headers, groups, path=CHAT, method="POST"):
    """Envoy Gateway authorization: first matching rule, operation and principals are ANDed."""
    (policy,) = kind(docs, "SecurityPolicy")
    authorization = policy["spec"]["authorization"]
    for rule in authorization["rules"]:
        operation = rule.get("operation", {})
        if method not in operation.get("methods", [method]):
            continue
        if "path" in operation and (operation["path"]["type"], operation["path"]["value"]) != ("Exact", path):
            continue
        principal = rule["principal"]
        if not all(headers.get(h["name"]) in h["values"] for h in principal.get("headers", [])):
            continue
        claims = principal["jwt"]["claims"]
        if all(c["name"] == "groups" and set(c["values"]) & set(groups) for c in claims):
            return rule["action"] == "Allow"
    return authorization["defaultAction"] == "Allow"


def upstream(docs, model, client_headers=None, body=None, attempt=0):
    """Returns the backend and request body that reach the model server; attempt 1 is the fallback."""
    headers = {**(client_headers or {}), MODEL_HEADER: model}
    rule = route(docs, headers)
    if rule is None:
        return None
    ref = sorted(rule["backendRefs"], key=lambda r: r.get("priority", 0))[attempt]
    sent = {**(body or {}), "model": ref.get("modelNameOverride", model)}
    mutation = ref.get("bodyMutation", {})
    for name in mutation.get("remove", []):
        sent.pop(name, None)
    for field in mutation.get("set", []):
        sent[field["path"]] = json.loads(field["value"])
    return ref["name"], sent
