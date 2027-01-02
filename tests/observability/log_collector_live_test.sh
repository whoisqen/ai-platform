#!/usr/bin/env bash
# Runs the collector against throwaway Loki and SeaweedFS containers (004 T006, T010); needs Docker and the aws CLI.
set -euo pipefail

repo=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
cd "$repo"
fail() { echo "FAIL: $*" >&2; exit 1; }
for tool in docker aws curl openssl gzip helm; do command -v "$tool" >/dev/null || fail "$tool is required"; done

chart=platform/monitoring/access-log
vector=$(sed -n 's/^image: //p' "$chart/values.yaml")
loki=docker.io/grafana/loki:3.7.11@sha256:4c86f2ad5003304c8da84d29da2279b04eb999d716f8089c88e4fa4a44b0781e
phrase=CONTROL-PHRASE-7f3a
subnet=10.233.47

mkdir -p .local
work=$(mktemp -d "$repo/.local/log-collector.XXXXXX")
id=aip-logtest-$(openssl rand -hex 3)
export AIP_CLUSTER=$id AIP_CACHE=$id PROFILE=local
cleanup() {
  docker rm -f -v "$id-vector" "$id-loki" "$id-s3" >/dev/null 2>&1 || true
  docker volume rm "$id-s3" >/dev/null 2>&1 || true
  docker network rm "$id" >/dev/null 2>&1 || true
  rm -rf "${work:?}" "$repo/.local/cache/${id:?}"
}
trap cleanup EXIT

docker network create --subnet "$subnet.0/24" "$id" >/dev/null || fail "cannot create the network $subnet.0/24"
scripts/local/s3.sh start
# shellcheck source=/dev/null
source ".local/cache/$id/s3/keys.env"
endpoint=http://$(scripts/local/s3.sh endpoint)
docker run -d --name "$id-loki" --network "$id" --network-alias loki.monitoring.svc -p 127.0.0.1::3100 "$loki" >/dev/null

record='{"start_time":"2027-01-02T10:00:00Z","stream_id":"1","route":"models","upstream_cluster":"local","response_code":200,"response_flags":"-","duration_ms":5,"bytes_received":10,"bytes_sent":20,"prompt":"'$phrase'"}'
pod=$work/pods/envoy-gateway-system_envoy-envoy-gateway-system-models-1a2b-x_uid/envoy
chat=$work/pods/librechat_librechat-x_uid/librechat
mkdir -p "$pod" "$chat" "$work/config"
now=$(date -u +%Y-%m-%dT%H:%M:%SZ)
printf '%s stdout F %s\n%s stdout F text %s\n' "$now" "$record" "$now" "$phrase" >"$pod/0.log"
printf '%s stdout F %s\n' "$now" "$phrase" >"$chat/0.log"
# the configuration the chart ships, with a short batch so that the test does not wait five minutes
helm template log-collector "$chart" --set s3.enabled=true --set "s3.endpoint=http://$subnet.232:8333" --set s3.bucket=access-log |
  "${PYTHON:-python3}" -c 'import pathlib, sys, yaml
data = next(d for d in yaml.safe_load_all(sys.stdin) if d and d["kind"] == "ConfigMap")["data"]
for name, text in data.items():
    pathlib.Path(sys.argv[1], name).write_text(text.replace("timeout_secs: 300", "timeout_secs: 3"))' "$work/config"
chmod -R a+rX "$work"

AWS_ACCESS_KEY_ID=$LOGGER_KEY AWS_SECRET_ACCESS_KEY=$LOGGER_SECRET docker run -d --name "$id-vector" --network "$id" \
  --read-only --cap-drop ALL --tmpfs /var/lib/vector:size=600m -v "$work/pods:/var/log/pods:ro" -v "$work/config:/etc/vector:ro" \
  -e AWS_ACCESS_KEY_ID -e AWS_SECRET_ACCESS_KEY \
  "$vector" --config /etc/vector/vector.yaml --config /etc/vector/s3.yaml >/dev/null

s3() { # ADMIN|LOGGER|WRITER s3api-arguments...
  local key=${1}_KEY secret=${1}_SECRET
  shift
  AWS_ACCESS_KEY_ID=${!key} AWS_SECRET_ACCESS_KEY=${!secret} AWS_DEFAULT_REGION=us-east-1 AWS_CONFIG_FILE=/dev/null \
    aws --endpoint-url "$endpoint" s3api "$@"
}

key=None
for _ in $(seq 60); do
  key=$(s3 ADMIN list-objects-v2 --bucket access-log --prefix access-log/ --query 'Contents[0].Key' --output text)
  [[ $key == None ]] || break
  sleep 1
done
[[ $key == access-log/*.log.gz ]] || fail "nothing was uploaded: $(docker logs "$id-vector" 2>&1 | tail -n 5)"
s3 ADMIN get-object --bucket access-log --key "$key" "$work/object.gz" >/dev/null
stored=$(gzip -dc "$work/object.gz")
[[ $(grep -c . <<<"$stored") == 1 && $stored == *'"stream_id":"1"'* ]] || fail "unexpected object: $stored"
[[ $stored != *"$phrase"* ]] || fail "the text reached the storage"
echo "PASS: the access log record is stored without the text ($key)"

denied() { # description identity s3api-arguments...
  local what=$1
  shift
  s3 "$@" >"$work/denied.log" 2>&1 || true
  grep -q AccessDenied "$work/denied.log" || fail "$what is allowed: $(cat "$work/denied.log")"
}
echo x >"$work/x"
denied "reading by the log writer" LOGGER get-object --bucket access-log --key "$key" "$work/got"
denied "listing by the log writer" LOGGER list-objects-v2 --bucket access-log
denied "deleting by the log writer" LOGGER delete-object --bucket access-log --key "$key"
denied "writing backups by the log writer" LOGGER put-object --bucket backups --key 6h/x --body "$work/x"
denied "writing the log by the backup writer" WRITER put-object --bucket access-log --key access-log/x --body "$work/x"
echo "PASS: the log writer only uploads to its own bucket"

rules=$(s3 ADMIN get-bucket-lifecycle-configuration --bucket access-log --query 'Rules[?Expiration.Days].[Filter.Prefix,Expiration.Days]' --output text)
[[ $(xargs <<<"$rules") == "access-log/ 365" ]] || fail "unexpected lifecycle: $rules"
echo "PASS: the access log expires after 365 days"

address=http://$(docker port "$id-loki" 3100/tcp | head -n 1)
for _ in $(seq 60); do
  found=$(curl -sG "$address/loki/api/v1/query_range" --data-urlencode 'query={job=~"gateway-access|platform"}' || true)
  [[ $found != *stream_id* ]] || break
  sleep 1
done
[[ $found == *stream_id* ]] || fail "Loki did not receive the record"
[[ $found != *"$phrase"* ]] || fail "the text reached Loki"
echo "PASS: Loki receives the record without the text"
