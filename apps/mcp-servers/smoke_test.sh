#!/usr/bin/env bash
# Checks the mcp-servers image: smoke_test.sh <image>; requires docker and curl.
set -euo pipefail

image=${1:?specify the image}
docker image inspect "$image" >/dev/null || { echo "no such image $image" >&2; exit 1; }
container=mcp-servers-smoke-$$
work=$(mktemp -d)
trap 'docker rm -f "$container" >/dev/null 2>&1 || true; rm -rf "${work:?}"' EXIT

die() {
  echo "Error: $*" >&2
  docker logs "$container" >&2 || true
  exit 1
}

user=$(docker image inspect --format '{{.Config.User}}' "$image")
[ "$user" = 65532:65532 ] || die "image user is '$user', not 65532:65532"

for server in search graph actions calc infra audit; do
  run=(docker run --name "$container" --read-only --cap-drop ALL --security-opt no-new-privileges
    --memory 128m --entrypoint "/usr/local/bin/$server")
  # the action log collector also needs these; it connects to the database only on a request
  settings=()
  [ "$server" != audit ] ||
    settings=(-e AUDIT_RELAY_SUBJECT=relay -e AUDIT_DATABASE_URL=postgres://writer@db.invalid/audit)

  # the server does not start without its settings
  if timeout 60 "${run[@]}" "$image" >"$work/log" 2>&1; then
    die "$server started without MCP_OIDC_*"
  fi
  grep -q 'issuer, JWKS URL and audience are required' "$work/log" ||
    die "$server: unexpected failure: $(cat "$work/log")"
  docker rm -f "$container" >/dev/null

  # issuer keys are fetched only during token verification, so no network is needed
  "${run[@]}" -d -p 127.0.0.1::8080 \
    -e MCP_OIDC_ISSUER=https://issuer.invalid \
    -e MCP_OIDC_JWKS_URL=https://issuer.invalid/keys \
    -e MCP_OIDC_AUDIENCE=mcp ${settings[@]+"${settings[@]}"} \
    "$image" >/dev/null
  address=$(docker port "$container" 8080/tcp | head -n1)

  status=000
  for _ in $(seq 30); do
    status=$(curl -s -m 5 -o "$work/body" -w '%{http_code}' -X POST "http://$address/v1/records") && break
    sleep 1
  done
  [ "$status" = 401 ] || die "$server: request without a token returned $status instead of 401"
  [ "$(cat "$work/body")" = '{"error":"unauthenticated"}' ] || die "$server: response $(cat "$work/body")"
  # no pipeline: grep -q under pipefail could cut docker logs short
  docker logs "$container" >"$work/log" 2>&1
  grep -q "INFO listening server=$server " "$work/log" || die "$server: the log shows a different program"
  docker rm -f "$container" >/dev/null
  echo "OK $server"
done
