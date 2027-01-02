#!/usr/bin/env bash
# Checks the queue image: smoke_test.sh <image>; requires docker and curl.
set -euo pipefail

image=${1:?specify the image}
docker image inspect "$image" >/dev/null || { echo "no such image $image" >&2; exit 1; }
container=queue-smoke-$$
work=$(mktemp -d)
trap 'docker rm -f "$container" >/dev/null 2>&1 || true; rm -rf "${work:?}"' EXIT

die() {
  echo "Error: $*" >&2
  docker logs "$container" >&2 || true
  exit 1
}

user=$(docker image inspect --format '{{.Config.User}}' "$image")
[ "$user" = 65532:65532 ] || die "image user is '$user', not 65532:65532"

run=(docker run --name "$container" --read-only --cap-drop ALL --security-opt no-new-privileges --memory 128m)

# the queue does not start without its settings
if timeout 60 "${run[@]}" "$image" >"$work/log" 2>&1; then
  die "queue started without settings"
fi
grep -q 'QUEUE_CONFIG is required' "$work/log" || die "unexpected failure: $(cat "$work/log")"
docker rm -f "$container" >/dev/null

# issuer keys are fetched only on a request or a readiness probe, so no network is needed
cat >"$work/config.json" <<'JSON'
{"upstream": "http://gateway.invalid:8080", "issuer": "https://issuer.invalid",
 "jwksUrl": "https://issuer.invalid/keys", "audiences": ["chat"],
 "pools": [{"name": "shared", "models": ["code", "general"], "concurrency": 1}]}
JSON
chmod 0755 "$work"
chmod 0644 "$work/config.json"
"${run[@]}" -d -p 127.0.0.1::8080 -p 127.0.0.1::9090 -v "$work/config.json:/etc/queue/config.json:ro" \
  -e QUEUE_CONFIG=/etc/queue/config.json "$image" >/dev/null
public=$(docker port "$container" 8080/tcp | head -n1)
admin=$(docker port "$container" 9090/tcp | head -n1)

status=000
for _ in $(seq 30); do
  status=$(curl -s -m 5 -o /dev/null -w '%{http_code}' "http://$admin/healthz") && break
  sleep 1
done
[ "$status" = 200 ] || die "healthz returned $status"

status=$(curl -s -m 15 -o /dev/null -w '%{http_code}' "http://$admin/readyz")
[ "$status" = 503 ] || die "readyz without signing keys returned $status instead of 503"

status=$(curl -s -m 5 -o /dev/null -w '%{http_code}' -X POST -d '{"model":"general"}' "http://$public/v1/chat/completions")
[ "$status" = 401 ] || die "request without a token returned $status instead of 401"

[ "$(curl -s -m 5 -o /dev/null -w '%{http_code}' "http://$public/metrics")" = 404 ] || die "metrics are on the public port"

# SIGTERM ends the process cleanly
docker stop -t 10 "$container" >/dev/null
[ "$(docker inspect --format '{{.State.ExitCode}}' "$container")" = 0 ] || die "unclean exit"
echo "OK queue"
