#!/usr/bin/env bash
# Every gateway dashboard panel returns data for two departments (004 SC-009): synthetic series offline, Prometheus with AIP_LIVE=1.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/../.."

dashboard=${AIP_DASHBOARD:-observability/dashboards/model-gateway.json}
read -r -a departments <<<"${AIP_DEPARTMENTS:-support sales}"

fail() {
  echo "FAIL: $*" >&2
  exit 1
}
((${#departments[@]} == 2)) || fail "AIP_DEPARTMENTS must name two departments"

mkdir -p .local
work=$(mktemp -d "$PWD/.local/gateway-dashboard-test.XXXXXX")
trap 'rm -rf "${work:?}"' EXIT

# Writes one query per panel target and department, and a promtool test with series of both departments.
python3 -I - "$dashboard" "$PWD" "$work" "${departments[@]}" <<'PY'
import json
import pathlib
import re
import sys

dashboard, root, work, *departments = sys.argv[1:]
root, work = pathlib.Path(root), pathlib.Path(work)
groups = re.search(r"groups: \[([^\]]*)\]", (root / "apps/gateway/metrics.yaml").read_text())[1].split(", ")
if unknown := set(departments) - set(groups):
    sys.exit(f"FAIL: not a department of apps/gateway/metrics.yaml: {sorted(unknown)}")


def walk(panels):
    for panel in panels:
        if panel["type"] == "row":
            yield from walk(panel.get("panels", []))
        else:
            yield panel


queries = []
for panel in walk(json.loads(pathlib.Path(dashboard).read_text())["panels"]):
    if not panel.get("targets"):
        sys.exit(f"FAIL: panel without a query: {panel['title']}")
    for target in panel["targets"]:
        for department in departments:
            expr = target["expr"]
            for variable, value in (("$route", ".*"), ("$model", ".*"), ("$department", department), ("$__rate_interval", "5m")):
                expr = expr.replace(variable, value)
            queries.append((f"{panel['title']} {target['refId']} [{department}]", expr))
if not queries:
    sys.exit("FAIL: no panels")
# a NaN is not equal to itself, so Grafana's "No data" and NaN both count as no data
(work / "queries.tsv").write_text("".join(f"{name}\tgroup(({expr}) == ({expr}))\n" for name, expr in queries))

series = {}


def add(metric, labels, step):
    text = ", ".join(f'{key}="{value}"' for key, value in labels.items())
    series[f"{metric}{{{text}}}"] = f"0+{step}x20" if step else "1x20"


for name in ("deepseek", "qwen-shared"):
    if not (root / f"serving/catalog/prod/{name}.yaml").is_file():
        sys.exit(f"FAIL: no catalog record {name}")
    add("kube_deployment_status_replicas_ready", {"namespace": "models", "deployment": name}, 0)
    for department in departments:
        labels = {"gen_ai_backend": f"models/{name}", "gen_ai_request_model": name, "department": department}
        for token_type in ("input", "output"):
            add("gen_ai_client_token_usage_sum", labels | {"gen_ai_token_type": token_type}, 600)
        add("gen_ai_server_request_duration_seconds_count", labels, 60)
        # bounds include the top bucket of each histogram, which the share panels select
        for metric, bounds in (
            ("gen_ai_server_request_duration_seconds_bucket", ("1.0", "81.92", "+Inf")),
            ("gen_ai_server_time_to_first_token_seconds_bucket", ("1.0", "60.0", "+Inf")),
            ("gen_ai_server_time_per_output_token_seconds_bucket", ("0.1", "1.0", "+Inf")),
        ):
            for bound in bounds:
                add(metric, labels | {"le": bound}, 60)

known = set((root / "observability/dashboards/metric-names.txt").read_text().split("\n"))
if missing := {key.split("{")[0] for key in series} - known:
    sys.exit(f"FAIL: synthetic series not in metric-names.txt: {sorted(missing)}")

checks = [
    {
        "expr": f'label_replace(group(({expr}) == ({expr})), "panel", {json.dumps(name)}, "", "")',
        "eval_time": "20m",
        "exp_samples": [{"labels": "{panel=%s}" % json.dumps(name), "value": 1}],
    }
    for name, expr in queries
]
test = {
    "rule_files": [str(root / "observability/alerts/cost-estimate.yaml")],
    "evaluation_interval": "1m",
    "tests": [
        {
            "interval": "1m",
            "input_series": [{"series": key, "values": values} for key, values in series.items()],
            "promql_expr_test": checks,
        }
    ],
}
# JSON is valid YAML
(work / "test.yaml").write_text(json.dumps(test))
PY

promtool test rules "$work/test.yaml" || fail "a panel returns no data for one of: ${departments[*]}"
echo "PASS: every panel returns data for ${departments[*]} on synthetic series"

if [[ ${AIP_LIVE:-} != 1 ]]; then
  echo "NOT CHECKED: panel data on the demo cluster needs AIP_LIVE=1"
  exit 0
fi

[[ -n ${KUBECONFIG:-} ]] || fail "set KUBECONFIG of the demo cluster"
[[ $(kubectl config current-context) == *@ai-platform-* ]] || fail "KUBECONFIG does not point to an ai-platform cluster"
# the department label comes from the verified token group, so the load needs one token per department
[[ -n ${AIP_GATEWAY_URL:-} && -n ${AIP_TOKEN_FIRST:-} && -n ${AIP_TOKEN_SECOND:-} ]] ||
  fail "set AIP_GATEWAY_URL, AIP_TOKEN_FIRST (${departments[0]}) and AIP_TOKEN_SECOND (${departments[1]})"
model=${AIP_MODEL:-general}

# tokens reach curl through files, not through the process list
(umask 077 && printf 'Authorization: Bearer %s\n' "$AIP_TOKEN_FIRST" >"$work/first.header" &&
  printf 'Authorization: Bearer %s\n' "$AIP_TOKEN_SECOND" >"$work/second.header")
load() {
  local header
  for header in "$work/first.header" "$work/second.header"; do
    curl -sS --fail-with-body --max-time 120 ${AIP_CA_FILE:+--cacert "$AIP_CA_FILE"} -o /dev/null \
      -H @"$header" -H 'Content-Type: application/json' "$AIP_GATEWAY_URL/v1/chat/completions" \
      -d "{\"model\":\"$model\",\"stream\":true,\"max_tokens\":16,\"messages\":[{\"role\":\"user\",\"content\":\"Say hello\"}]}" ||
      fail "the load request with $(basename "$header" .header) token failed"
  done
}
query() { # expr
  local encoded
  encoded=$(python3 -I -c 'import sys, urllib.parse; print(urllib.parse.quote(sys.argv[1]))' "$1")
  kubectl -n monitoring exec deployment/prometheus -- wget -qO- "http://127.0.0.1:9090/api/v1/query?query=$encoded"
}
has_data() {
  python3 -I -c 'import json, sys; sys.exit(not json.load(sys.stdin)["data"]["result"])'
}

# the load goes on while waiting, because rate panels and the hourly cost rule need recent samples
deadline=$((SECONDS + ${AIP_LIMIT_SECONDS:-600}))
while :; do
  load
  empty=()
  while IFS=$'\t' read -r name expr; do
    answer=$(query "$expr" </dev/null) || fail "Prometheus did not answer"
    has_data <<<"$answer" || empty+=("$name")
  done <"$work/queries.tsv"
  ((${#empty[@]})) || break
  ((SECONDS < deadline)) || fail "no data: $(printf '%s; ' "${empty[@]}")"
  sleep 15
done
echo "PASS: every panel returns data for ${departments[*]} on the demo cluster"
