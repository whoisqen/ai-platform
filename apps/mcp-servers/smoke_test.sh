#!/usr/bin/env bash
# Перевіряє образ mcp-servers: smoke_test.sh <образ>; потрібні docker і curl.
set -euo pipefail

image=${1:?вкажіть образ}
docker image inspect "$image" >/dev/null || { echo "немає образу $image" >&2; exit 1; }
container=mcp-servers-smoke-$$
work=$(mktemp -d)
trap 'docker rm -f "$container" >/dev/null 2>&1 || true; rm -rf "${work:?}"' EXIT

die() {
  echo "Помилка: $*" >&2
  docker logs "$container" >&2 || true
  exit 1
}

user=$(docker image inspect --format '{{.Config.User}}' "$image")
[ "$user" = 65532:65532 ] || die "користувач образу '$user', а не 65532:65532"

for server in search graph actions calc infra; do
  run=(docker run --name "$container" --read-only --cap-drop ALL --security-opt no-new-privileges
    --memory 128m --entrypoint "/usr/local/bin/$server")

  # без налаштувань сервер не стартує
  if timeout 60 "${run[@]}" "$image" >"$work/log" 2>&1; then
    die "$server запустився без MCP_OIDC_*"
  fi
  grep -q 'issuer, JWKS URL and audience are required' "$work/log" ||
    die "$server: неочікувана відмова: $(cat "$work/log")"
  docker rm -f "$container" >/dev/null

  # ключі видавця завантажуються лише під час перевірки токена, тож мережа не потрібна
  "${run[@]}" -d -p 127.0.0.1::8080 \
    -e MCP_OIDC_ISSUER=https://issuer.invalid \
    -e MCP_OIDC_JWKS_URL=https://issuer.invalid/keys \
    -e MCP_OIDC_AUDIENCE=mcp \
    "$image" >/dev/null
  address=$(docker port "$container" 8080/tcp | head -n1)

  status=000
  for _ in $(seq 30); do
    status=$(curl -s -m 5 -o "$work/body" -w '%{http_code}' -X POST "http://$address/") && break
    sleep 1
  done
  [ "$status" = 401 ] || die "$server: запит без токена дав $status замість 401"
  [ "$(cat "$work/body")" = '{"error":"unauthenticated"}' ] || die "$server: відповідь $(cat "$work/body")"
  # не конвеєр: grep -q під pipefail міг би обірвати docker logs
  docker logs "$container" >"$work/log" 2>&1
  grep -q "INFO listening server=$server " "$work/log" || die "$server: у журналі інша програма"
  docker rm -f "$container" >/dev/null
  echo "OK $server"
done
