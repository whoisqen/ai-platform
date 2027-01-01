#!/usr/bin/env bash
# Checks chat-secrets.sh against stubs of the cluster and OpenTofu; no cluster needed.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/../.."
repo=$PWD
script=$repo/scripts/local/chat-secrets.sh

fail() {
  echo "FAIL: $*" >&2
  exit 1
}

[[ -x $script ]] || fail "scripts/local/chat-secrets.sh is missing or not executable"

mkdir -p .local
work=$(mktemp -d "$repo/.local/chat-secrets-test.XXXXXX")
trap 'rm -rf "${work:?}"' EXIT
mkdir -p "$work/bin" "$work/.local/cluster" "$work/objects"
: >"$work/.local/cluster/kubeconfig"

cat >"$work/bin/kubectl" <<'STUB'
#!/usr/bin/env bash
set -euo pipefail
printf 'kubectl %s\n' "$*" >>"$STUB/argv"
[[ $1 == --kubeconfig && $2 == "$STUB/.local/cluster/kubeconfig" ]] || { echo "foreign kubeconfig" >&2; exit 1; }
shift 2
case "$*" in
  "get namespace "* | "create namespace "*) ;;
  "-n ingress get secret local-ca"*) printf test-ca | base64 -w0 ;;
  "-n qdrant get secret qdrant-api-keys -o jsonpath={.data.api-key}") printf write-key | base64 -w0 ;;
  "-n qdrant get secret qdrant-api-keys -o jsonpath={.data.read-only-api-key}") printf read-key | base64 -w0 ;;
  "-n "*" get secret "*" --ignore-not-found -o name") [[ ! -e $STUB/objects/$2.$5 ]] || echo "secret/$5" ;;
  "-n librechat get secret librechat-mongodb -o jsonpath="*) cat "$STUB/librechat-mongodb.password" ;;
  "-n postgres get secret indexer-db -o jsonpath="*) cat "$STUB/indexer-db.password" ;;
  *" patch secret librechat --type merge --patch-file /dev/stdin") cat >>"$STUB/patches" ;;
  "create -f -" | "apply --server-side --force-conflicts -f -")
    manifest=$(cat)
    name=$(awk '$1 == "name:" {print $2; exit}' <<<"$manifest")
    namespace=$(awk '$1 == "namespace:" {print $2; exit}' <<<"$manifest")
    : >"$STUB/objects/$namespace.$name"
    sed -n 's/^  password: "\(.*\)"$/\1/p' <<<"$manifest" | tr -d '\n' | base64 -w0 >"$STUB/$name.password"
    printf '%s\n---\n' "$manifest" >>"$STUB/manifests" ;;
  *) echo "unexpected kubectl call: $*" >&2; exit 1 ;;
esac
STUB

cat >"$work/bin/tofu" <<'STUB'
#!/usr/bin/env bash
set -euo pipefail
printf 'tofu %s\n' "$*" >>"$STUB/argv"
[[ -z ${STUB_NO_STATE:-} ]] || exit 1
printf '{"chat":"stub-client-secret"}\n'
STUB
chmod +x "$work/bin/kubectl" "$work/bin/tofu"

run() { STUB=$work PATH=$work/bin:$PATH AIP_DIR=$work/.local/cluster PROFILE=${PROFILE:-local} "$script" >"$work/out" 2>&1; }

if PROFILE=prod run; then fail "runs for prod"; fi
[[ ! -e $work/argv ]] || fail "prod: the cluster was touched"
if STUB_NO_STATE=1 run; then fail "succeeds without the client secret"; fi

: >"$work/manifests"
run || fail "first run failed: $(cat "$work/out")"
for want in 'name: librechat$' 'name: librechat-mongodb$' 'name: local-ca$' 'oidc-client-secret: "stub-client-secret"' \
  'mongo-uri: "mongodb://librechat:[0-9a-f]{32}@librechat-mongodb:27017/LibreChat\?authSource=admin"' \
  'creds-key: "[0-9a-f]{64}"' 'creds-iv: "[0-9a-f]{32}"'; do
  grep -Eq -- "$want" "$work/manifests" || fail "no $want"
done
password=$(sed -n 's/^  password: "\(.*\)"$/\1/p' "$work/manifests" | head -n 1)
grep -q "librechat:$password@" "$work/manifests" || fail "the database password differs from the URI"
for want in 'database-url: "postgres://indexer:[0-9a-f]{32}@indexer-db-rw\.postgres\.svc:5432/indexer\?sslmode=require"' \
  'qdrant-api-key: "write-key"' 'qdrant-api-key: "read-key"' 'type: kubernetes\.io/basic-auth'; do
  grep -Eq -- "$want" "$work/manifests" || fail "no $want"
done
# search must never get the write key
if awk '/^---/ {doc = ""} {doc = doc $0 "\n"} /write-key/ && doc ~ /namespace: mcp/ {found = 1} END {exit !found}' "$work/manifests"; then
  fail "the search server has the write key"
fi
if grep -qE 'stub-client-secret|write-key|read-key|[0-9a-f]{32}' "$work/argv" "$work/out"; then fail "a secret is in arguments or output"; fi

: >"$work/manifests"
run || fail "second run failed: $(cat "$work/out")"
if grep -q 'creds-key' "$work/manifests"; then fail "a second run replaced the generated keys"; fi
grep -q "$(printf stub-client-secret | base64 -w0)" "$work/patches" || fail "a second run does not refresh the client secret"

echo "PASS: chat secrets"
