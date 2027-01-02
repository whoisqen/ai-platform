#!/usr/bin/env bash
# Checks the Langfuse chart without a cluster; the upstream chart is downloaded from langfuse.github.io (004 T009).
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/../.."

fail() {
  echo "FAIL: $*" >&2
  exit 1
}

chart=platform/monitoring/langfuse
for file in "$chart"/{Chart.yaml,Chart.lock,values.yaml,values-{local,local-lite,ci,prod}.yaml,network-policy.yaml,README.md} \
  "$chart"/templates/{network-policy,clickhouse,clickhouse-config,database,retention}.yaml "$chart"/files/{clickhouse-ttl,s3-lifecycle}.sh; do
  [[ -f "$file" ]] || fail "$file: missing chart file"
done

version=2.4.3
sha256=c0310d383d285d8944246e266336dab9f8a6519e6be37c90e43d67c2f17cef73
repo=https://langfuse.github.io/langfuse-k8s
for file in Chart.yaml Chart.lock; do
  grep -Eq "^ *(- )?version: $version\$" "$chart/$file" || fail "$file: chart version is not $version"
done

mkdir -p .local
work="$(mktemp -d "$PWD/.local/langfuse-test.XXXXXX")"
trap 'rm -rf "$work"' EXIT
cp -R "$chart" "$work/chart"
rm -rf "$work/chart/charts"
mkdir "$work/chart/charts"
helm pull langfuse --repo "$repo" --version "$version" --destination "$work/chart/charts" >/dev/null
echo "$sha256  $work/chart/charts/langfuse-$version.tgz" | sha256sum --check --quiet || fail "the chart archive changed"

render() {
  helm template langfuse "$work/chart" --namespace langfuse --kube-version 1.37.4 "$@"
}

# The shared values have no storage address: without one Langfuse would fall back to AWS.
if render >/dev/null 2>"$work/noaddress.log"; then fail "renders without an S3 endpoint"; fi
grep -q 's3.endpoint' "$work/noaddress.log" || fail "failed for another reason: $(cat "$work/noaddress.log")"

out="$work/rendered.yaml"
render -f "$work/chart/values-local.yaml" >"$out"
# The repository check renders every chart for every profile.
for profile in local-lite ci prod; do
  render -f "$work/chart/values-$profile.yaml" >/dev/null || fail "profile $profile does not render"
done
# In prod OpenTofu owns the bucket and its lifecycle rules (infra/modules/storage/langfuse.tf).
render -f "$work/chart/values-prod.yaml" >"$work/prod.yaml"
python3 -B - "$work/prod.yaml" <<'PY'
import sys, yaml

docs = [d for d in yaml.safe_load_all(open(sys.argv[1])) if d]
named = {(d["kind"], d["metadata"]["name"]): d for d in docs}
job = named["CronJob", "langfuse-retention"]["spec"]["jobTemplate"]["spec"]["template"]["spec"]
web = named["Deployment", "langfuse-web"]["spec"]["template"]["spec"]["containers"][-1]
env = {e["name"]: e.get("value") for e in web["env"]}
assert [c["name"] for c in job["containers"]] == ["clickhouse-ttl"], "prod runs the S3 lifecycle step"
assert "langfuse-s3-lifecycle" not in yaml.safe_dump(docs), "prod refers to the lifecycle key"
assert ("NetworkPolicy", "langfuse-retention-s3") not in named, "the prod retention job reaches the storage"
assert ("NetworkPolicy", "langfuse-web-s3") in named, "prod web does not reach the storage"
assert env["LANGFUSE_S3_EVENT_UPLOAD_BUCKET"] == "example-langfuse", env["LANGFUSE_S3_EVENT_UPLOAD_BUCKET"]
assert env["LANGFUSE_S3_EVENT_UPLOAD_REGION"] == "eu-north1", env["LANGFUSE_S3_EVENT_UPLOAD_REGION"]
PY

# CloudNativePG resources have no bundled schema.
kubeconform -strict -summary -kubernetes-version 1.37.4 -skip Cluster "$out" || fail "Kubernetes 1.37 schemas"

python3 -B - "$out" "$work" <<'PY'
import pathlib, re, sys, xml.etree.ElementTree as ET, yaml

rendered = [d for d in yaml.safe_load_all(open(sys.argv[1])) if d]
# helm test pods are never installed: Argo CD skips the test hook.
tests = [d for d in rendered if (d["metadata"].get("annotations") or {}).get("helm.sh/hook") == "test"]
docs = [d for d in rendered if d not in tests]
work = pathlib.Path(sys.argv[2])
errors = []


def check(ok, message):
    if not ok:
        errors.append(message)


def kind(name):
    return {d["metadata"]["name"]: d for d in docs if d["kind"] == name}


check(all(d["kind"] == "Pod" for d in tests), "a test hook is not a Pod")
# The upstream chart always renders its app Secret; it must stay empty.
app = [d for d in docs if d["kind"] == "Secret" and d["metadata"]["name"] == "langfuse-app"]
check(all(not d.get("data") and not d.get("stringData") for d in app), "a credential is generated at render time")
docs = [d for d in docs if d not in app]

# No credential is generated at render time and nothing gets rights in the API.
for other in ("Secret", "Role", "RoleBinding", "ClusterRole", "ClusterRoleBinding", "Pod", "Job", "Ingress",
              "CustomResourceDefinition"):
    check(not kind(other), f"unexpected {other}: {sorted(kind(other))}")
check(not [d for d in docs if "helm.sh/hook" in (d["metadata"].get("annotations") or {})], "a Helm hook is rendered")
check(set(kind("Deployment")) == {"langfuse-web", "langfuse-worker", "langfuse-redis"}, f"Deployment: {sorted(kind('Deployment'))}")
check(set(kind("StatefulSet")) == {"langfuse-clickhouse"}, f"StatefulSet: {sorted(kind('StatefulSet'))}")
check(set(kind("CronJob")) == {"langfuse-retention"}, f"CronJob: {sorted(kind('CronJob'))}")
check(all(s["spec"].get("type", "ClusterIP") == "ClusterIP" for s in kind("Service").values()), "a Service is exposed")
check([p["port"] for p in kind("Service")["langfuse-web"]["spec"]["ports"]] == [3000], "langfuse-web port")

workloads = [d for d in docs if d["kind"] in ("Deployment", "StatefulSet", "CronJob")]
templates = {}
for d in workloads:
    spec = d["spec"]["jobTemplate"]["spec"] if d["kind"] == "CronJob" else d["spec"]
    templates[d["metadata"]["name"]] = spec["template"]
pods = {name: t["spec"] for name, t in templates.items()}
(work / "workloads.yaml").write_text(yaml.safe_dump_all(workloads + list(kind("ConfigMap").values())))

images = {}
for name, pod in pods.items():
    check(pod.get("automountServiceAccountToken") is False, f"{name}: mounts a service account token")
    for c in pod.get("initContainers", []) + pod["containers"]:
        images.setdefault(name, set()).add(c["image"])
        check(re.fullmatch(r"docker\.io/[a-z0-9/-]+:[A-Za-z0-9._-]+@sha256:[0-9a-f]{64}", c["image"]),
              f"{name}: image is not pinned by digest: {c['image']}")
        limits = c.get("resources", {}).get("limits", {})
        check({"cpu", "memory"} <= set(limits), f"{name}/{c['name']}: no CPU and memory limits")
        context = {**pod.get("securityContext", {}), **c.get("securityContext", {})}
        check(context.get("runAsNonRoot") is True, f"{name}/{c['name']}: may run as root")
        check(context.get("allowPrivilegeEscalation") is False, f"{name}/{c['name']}: may escalate")
        check(context.get("capabilities", {}).get("drop") == ["ALL"], f"{name}/{c['name']}: keeps capabilities")

allowed_secrets = {"langfuse-core", "langfuse-db", "langfuse-redis", "langfuse-clickhouse", "langfuse-s3",
                   "langfuse-s3-lifecycle"}
used = set()
for name, pod in pods.items():
    for c in pod.get("initContainers", []) + pod["containers"]:
        for e in c.get("env", []):
            ref = e.get("valueFrom", {}).get("secretKeyRef")
            if ref:
                used.add(ref["name"])
    for v in pod.get("volumes", []):
        if "secret" in v:
            used.add(v["secret"]["secretName"])
check(used == allowed_secrets, f"Secrets referenced: {sorted(used)}")

# The application key cannot change the retention rules and the lifecycle key is only in the retention job.
for name, pod in pods.items():
    if name != "langfuse-retention":
        check("langfuse-s3-lifecycle" not in yaml.safe_dump(pod), f"{name}: has the lifecycle key")


def env(name):
    return {e["name"]: e for e in pods[name]["containers"][-1].get("env", [])}


for name in ("langfuse-web", "langfuse-worker"):
    values = {key: e.get("value") for key, e in env(name).items()}
    for key, want in {
        "TELEMETRY_ENABLED": "false", "AUTH_DISABLE_SIGNUP": "true", "CLICKHOUSE_CLUSTER_ENABLED": "false",
        "CLICKHOUSE_URL": "http://langfuse-clickhouse:8123",
        "CLICKHOUSE_MIGRATION_URL": "clickhouse://langfuse-clickhouse:9000",
        "DATABASE_HOST": "langfuse-db-rw.postgres.svc", "LANGFUSE_S3_EVENT_UPLOAD_BUCKET": "langfuse",
    }.items():
        check(values.get(key) == want, f"{name}: {key}={values.get(key)}")
    endpoints = {values[k] for k in values if k.startswith("LANGFUSE_S3_") and k.endswith("_ENDPOINT")}
    check(endpoints == {"http://10.5.0.232:8333"}, f"{name}: S3 endpoints {endpoints}")
    for key in ("SALT", "ENCRYPTION_KEY", "NEXTAUTH_SECRET", "DATABASE_PASSWORD", "REDIS_PASSWORD",
                "CLICKHOUSE_PASSWORD", "LANGFUSE_S3_EVENT_UPLOAD_SECRET_ACCESS_KEY"):
        check("secretKeyRef" in env(name).get(key, {}).get("valueFrom", {}), f"{name}: {key} is not from a Secret")
    ai = {k: v for k, v in values.items() if k.startswith("LANGFUSE_AI_")}
    check(set(ai.values()) <= {"false"}, f"{name}: AI features are configured: {ai}")
    # The list of ClickHouse tables with a TTL is checked against this version only.
    check(all(":4.106.0@" in i for i in images[name]), f"{name}: classify the ClickHouse tables of the new version")

# ClickHouse keeps only a short query log of its own and takes the password from the environment.
config = kind("ConfigMap")["langfuse-clickhouse"]["data"]
server, users = ET.fromstring(config["server.xml"]), ET.fromstring(config["users.xml"])
# Langfuse polls query_log (background migrations), so it stays for one day.
ttl = server.find("query_log/ttl")
check(server.find("query_log").get("remove") is None and ttl is not None
      and ttl.text == "event_date + INTERVAL 1 DAY DELETE", "ClickHouse query_log is not kept for one day")
for log in ("query_thread_log", "query_views_log", "text_log", "trace_log", "part_log", "session_log",
            "opentelemetry_span_log", "processors_profile_log", "asynchronous_insert_log"):
    node = server.find(log)
    check(node is not None and node.get("remove") == "1", f"ClickHouse keeps {log}")
# subPath mounts never refresh, so a changed configuration must restart the server.
annotations = templates["langfuse-clickhouse"]["metadata"].get("annotations", {})
check(re.fullmatch(r"[0-9a-f]{64}", annotations.get("checksum/config", "")), "ClickHouse: no configuration checksum")
password = users.find("users/default/password")
check(password is not None and password.get("from_env") == "CLICKHOUSE_PASSWORD", "ClickHouse password source")

cluster = kind("Cluster")
check(set(cluster) == {"langfuse-db"}, f"Cluster: {sorted(cluster)}")
db = cluster.get("langfuse-db", {})
check(db.get("metadata", {}).get("namespace") == "postgres", "the database is not in the postgres namespace")
check(re.search(r"@sha256:[0-9a-f]{64}$", db.get("spec", {}).get("imageName", "")), "database image without a digest")
check(db.get("metadata", {}).get("annotations", {}).get("helm.sh/resource-policy") == "keep", "database is not kept")

# Every pod is restricted both ways; only the S3 rules name an address.
policies = [d for d in docs if d["kind"] == "NetworkPolicy"]
for p in policies:
    check(p["metadata"].get("namespace") in ("langfuse", "postgres"), f"{p['metadata']['name']}: no namespace")
    check(p["spec"]["policyTypes"] == ["Ingress", "Egress"] or p["metadata"]["name"].endswith("-s3"),
          f"{p['metadata']['name']}: one direction is open")
for name, template in templates.items():
    labels = template["metadata"]["labels"]
    selected = [p for p in policies if p["metadata"]["namespace"] == "langfuse"
                and p["spec"]["podSelector"]["matchLabels"].items() <= labels.items()]
    check([p for p in selected if p["spec"]["policyTypes"] == ["Ingress", "Egress"]], f"{name}: no NetworkPolicy selects it")
    blocks = [peer["ipBlock"]["cidr"] for p in selected for r in p["spec"].get("egress", []) for peer in r.get("to", [])
              if "ipBlock" in peer]
    want = ["10.5.0.232/32"] if name in ("langfuse-web", "langfuse-worker", "langfuse-retention") else []
    check(blocks == want, f"{name}: addresses {blocks}")

retention = pods["langfuse-retention"]["containers"]
check({c["name"] for c in retention} == {"clickhouse-ttl", "s3-lifecycle"}, "retention containers")
for c in retention:
    values = {e["name"]: e.get("value") for e in c["env"]}
    check(values.get("RETENTION_DAYS") == "30", f"{c['name']}: retention is not 30 days")

for e in errors:
    print(f"FAIL: {e}", file=sys.stderr)
sys.exit(bool(errors))
PY

# Admission policies of the repository accept the pods and ConfigMaps and reject a tag without a digest.
for policy in policies/images/public-images.yaml policies/pods/*.yaml policies/secrets/*.yaml; do
  kyverno apply "$policy" --resource "$work/workloads.yaml" >"$work/kyverno.log" 2>&1 ||
    fail "$policy rejects Langfuse: $(cat "$work/kyverno.log")"
  grep -Eq 'pass: [1-9][0-9]*, fail: 0, warn: 0, error: 0' "$work/kyverno.log" ||
    fail "$policy did not check Langfuse: $(cat "$work/kyverno.log")"
done
sed -E 's/@sha256:[0-9a-f]{64}//' "$work/workloads.yaml" >"$work/tag-only.yaml"
if kyverno apply policies/images/public-images.yaml --resource "$work/tag-only.yaml" >"$work/denied.log" 2>&1; then
  fail "an image without a digest is accepted"
fi

# The retention scripts against a fake curl: nothing talks to ClickHouse or S3.
mkdir "$work/bin"
cat >"$work/bin/curl" <<'SH'
#!/bin/sh
# Records the arguments and stdin; answers the table list from FAKE_TABLES and the HTTP code from FAKE_CODE.
config=$(cat)
printf '%s\n' "$*" >>"$FAKE_LOG"
printf '%s\n' "$config" >>"$FAKE_STDIN"
case "$*" in
  *system.tables*) cat "$FAKE_TABLES" ;;
  *'%{http_code}'*) printf '%s' "${FAKE_CODE:-200}" ;;
esac
SH
chmod +x "$work/bin/curl"

run() { # script
  : >"$work/args"
  : >"$work/stdin"
  PATH="$work/bin:$PATH" FAKE_LOG="$work/args" FAKE_STDIN="$work/stdin" FAKE_TABLES="$work/tables" \
    RETENTION_DAYS=30 CLICKHOUSE_URL=http://clickhouse:8123 CLICKHOUSE_USER=default CLICKHOUSE_PASSWORD=fake-pass \
    CLICKHOUSE_DB=default S3_ENDPOINT=http://s3:8333 S3_BUCKET=langfuse S3_REGION=us-east-1 \
    S3_ACCESS_KEY=fake-id S3_SECRET_KEY=fake-secret sh "$chart/files/$1.sh" >"$work/script.log" 2>&1
}

# Every MergeTree table that the migrations of Langfuse 4.106.0 leave behind.
expiring="traces:timestamp observations:start_time scores:timestamp blob_storage_file_log:created_at
dataset_run_items_rmt:created_at events_full:start_time events_core:start_time topics:created_at
topic_facet_summaries:unit_start_time topic_assignments:unit_start_time topic_assignments_by_trace:unit_start_time
audit_logs:timestamp billable_events:ingested_at"

: >"$work/tables"
for entry in $expiring; do
  printf '%s\tReplacingMergeTree ORDER BY id SETTINGS index_granularity = 8192\n' "${entry%:*}" >>"$work/tables"
done
printf 'observations_batch_staging\tReplacingMergeTree TTL x + toIntervalHour(48)\nschema_migrations\tMergeTree ORDER BY sequence\n' >>"$work/tables"
run clickhouse-ttl || fail "TTL script: $(cat "$work/script.log")"
for entry in $expiring; do
  grep -qF "ALTER TABLE default.${entry%:*} MODIFY TTL toDateTime(${entry#*:}) + INTERVAL 30 DAY" "$work/args" ||
    fail "no TTL for ${entry%:*}"
done
(($(grep -c 'ALTER TABLE' "$work/args") == $(wc -w <<<"$expiring"))) || fail "unexpected ALTER"
if grep -q 'fake-pass' "$work/args"; then fail "the ClickHouse password is in the process arguments"; fi

printf 'traces\tReplacingMergeTree ORDER BY id TTL toDateTime(timestamp) + toIntervalDay(30) SETTINGS x = 1\n' >"$work/tables"
run clickhouse-ttl || fail "TTL script on a current table: $(cat "$work/script.log")"
if grep -q 'ALTER TABLE' "$work/args"; then fail "a correct TTL is set again"; fi

printf 'traces\tReplacingMergeTree TTL toDateTime(timestamp) + toIntervalDay(300) SETTINGS x = 1\n' >"$work/tables"
run clickhouse-ttl || fail "TTL script on a longer TTL: $(cat "$work/script.log")"
grep -q 'ALTER TABLE default.traces MODIFY TTL' "$work/args" || fail "a longer TTL is kept"

printf 'new_table\tMergeTree\ntraces\tMergeTree\n' >"$work/tables"
if run clickhouse-ttl; then fail "an unclassified table is accepted"; fi
grep -q 'new_table' "$work/script.log" || fail "the unclassified table is not named"
grep -q 'ALTER TABLE default.traces MODIFY TTL' "$work/args" || fail "an unknown table stops the other TTLs"

: >"$work/tables"
if run clickhouse-ttl; then fail "no tables is reported as success"; fi

run s3-lifecycle || fail "lifecycle script: $(cat "$work/script.log")"
for want in '<Filter><Prefix></Prefix></Filter><Expiration><Days>30</Days></Expiration>' \
  '<NoncurrentVersionExpiration><NoncurrentDays>1</NoncurrentDays></NoncurrentVersionExpiration>' \
  'http://s3:8333/langfuse?lifecycle' 'Content-MD5: '; do
  grep -qF -- "$want" "$work/args" || fail "lifecycle: no $want"
done
body=$(grep -o '<LifecycleConfiguration>.*</LifecycleConfiguration>' "$work/args")
grep -qF "Content-MD5: $(printf '%s' "$body" | openssl md5 -binary | base64)" "$work/args" || fail "lifecycle: wrong Content-MD5"
if grep -q 'fake-secret' "$work/args"; then fail "the S3 key is in the process arguments"; fi
if FAKE_CODE=403 run s3-lifecycle; then fail "a refused bucket is reported as success"; fi

echo "PASS: Langfuse chart"
