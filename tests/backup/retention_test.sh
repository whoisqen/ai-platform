#!/usr/bin/env bash
# Retention of backup copies (004 T019); AIP_CONTAINER=1 adds expiry and delete protection on a throwaway SeaweedFS.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/../.."

fail() {
  echo "FAIL: $*" >&2
  exit 1
}

retention=infra/modules/storage/retention.tf
image=chrislusf/seaweedfs:4.59@sha256:99e4fa17c0e5e449e75faa67957a6216b4c342f9c5ab868474c25d5f028c3aef

mkdir -p .local
work="$(mktemp -d "$PWD/.local/retention-test.XXXXXX")"
container=aip-retention-test-${work##*.}
cleanup() {
  [[ -z ${started:-} ]] || docker rm -f -v "$container" >/dev/null 2>&1 || true
  rm -rf "${work:?}"
}
trap cleanup EXIT

# --- offline: the periods, and every job writes under a prefix that expires ---
declare -A days
while read -r prefix period; do
  days[$prefix]=$period
done < <(sed -n 's/^ *"\([a-z0-9]*\/\)" *= *\([0-9]*\)$/\1 \2/p' "$retention")

periods=$(for prefix in "${!days[@]}"; do echo "$prefix${days[$prefix]}"; done | sort | xargs)
[[ $periods == "6h/3 daily/14 openbao/14 weekly/56" ]] || fail "$retention: unexpected periods: $periods"

covered() {
  [[ -n ${days[${1%%/*}/]:-} ]] || fail "$2 writes to $1, which has no retention rule"
}

# The operator dependency is dropped, so no chart repository is needed.
cp -R platform/data/postgres "$work/postgres"
rm -rf "$work/postgres/charts" "$work/postgres/Chart.lock"
sed -i '/^dependencies:/,$d' "$work/postgres/Chart.yaml"
helm template postgres "$work/postgres" \
  --set-json 'backup.databases=[{"name":"example","database":"example","secretName":"example-app"}]' >"$work/postgres.yaml"
helm template backup platform/data/backup >"$work/backup.yaml"

for chart in postgres backup; do
  mapfile -t prefixes < <(sed -n 's/.*name: PREFIX, value: "\{0,1\}\([^"}]*\)"\{0,1\}}.*/\1/p' "$work/$chart.yaml")
  ((${#prefixes[@]})) || fail "$chart: no upload prefix rendered"
  for prefix in "${prefixes[@]}"; do covered "$prefix" "$chart"; done
done

netbird=infra/modules/netbird/files/backup.sh
mapfile -t tiers < <(grep -oE 'tiers\+?=\([^)]*\)' "$netbird" | sed 's/.*(\(.*\))/\1/' | tr ' ' '\n')
((${#tiers[@]} == 3)) || fail "$netbird: expected three tiers"
for tier in "${tiers[@]}"; do covered "$tier" "$netbird"; done

echo "PASS: retention periods cover every backup job"

if [[ ${AIP_CONTAINER:-} != 1 ]]; then
  echo "SKIP: expiry and delete protection need AIP_CONTAINER=1 and Docker"
  exit 0
fi

# --- container: copies expire by prefix, and the writer cannot delete them ---
command -v aws >/dev/null || fail "the aws CLI is required"

admin_secret=$(openssl rand -hex 16)
writer_secret=$(openssl rand -hex 16)
resources=$(for prefix in "${!days[@]}"; do printf '\\"arn:aws:s3:::copies/%s*\\",' "$prefix"; done)
# A "Write" action of SeaweedFS includes delete, so the writer gets a policy with PutObject only.
cat >"$work/s3.json" <<JSON
{"identities": [
  {"name": "admin", "credentials": [{"accessKey": "admin", "secretKey": "$admin_secret"}], "actions": ["Admin", "Read", "Write", "List"]},
  {"name": "writer", "credentials": [{"accessKey": "writer", "secretKey": "$writer_secret"}], "actions": [], "policyNames": ["upload"]}],
 "policies": [{"name": "upload", "content": "{\"Version\":\"2012-10-17\",\"Statement\":[{\"Effect\":\"Allow\",\"Action\":[\"s3:PutObject\"],\"Resource\":[${resources%,}]}]}"}]}
JSON
chmod 644 "$work/s3.json"

docker run -d --name "$container" -p 127.0.0.1::8333 -v "$work/s3.json:/etc/s3.json:ro" \
  "$image" server -dir=/data -s3 -s3.config=/etc/s3.json >/dev/null
started=1
endpoint=http://$(docker port "$container" 8333/tcp | head -n 1)

s3() {
  local key=$1 secret=$admin_secret
  shift
  [[ $key == admin ]] || secret=$writer_secret
  AWS_ACCESS_KEY_ID=$key AWS_SECRET_ACCESS_KEY=$secret AWS_DEFAULT_REGION=us-east-1 AWS_CONFIG_FILE=/dev/null \
    aws --endpoint-url "$endpoint" s3api "$@"
}
shell() { echo "$1" | docker exec -i "$container" sh -c 'cd /tmp && weed shell 2>&1'; }

for ((n = 0; ; n++)); do
  s3 admin create-bucket --bucket copies >"$work/ready.log" 2>&1 && break
  ((n < 60)) || fail "SeaweedFS did not start: $(tail -n 3 "$work/ready.log")"
  sleep 1
done
s3 admin put-bucket-versioning --bucket copies --versioning-configuration Status=Enabled
echo copy >"$work/copy"
echo other >"$work/other"

# Fails unless the request is answered with AccessDenied.
denied() {
  local what=$1
  shift
  if s3 writer "$@" >"$work/denied.log" 2>&1; then
    grep -q AccessDenied "$work/denied.log" || fail "the writer could $what"
  else
    grep -q AccessDenied "$work/denied.log" || fail "$what: unexpected error: $(cat "$work/denied.log")"
  fi
}

for prefix in "${!days[@]}"; do
  key=${prefix}kept
  version=$(s3 writer put-object --bucket copies --key "$key" --body "$work/copy" --query VersionId --output text)
  denied "delete a copy under $prefix" delete-object --bucket copies --key "$key"
  denied "delete a version under $prefix" delete-object --bucket copies --key "$key" --version-id "$version"
  denied "batch delete under $prefix" delete-objects --bucket copies --delete "Objects=[{Key=$key}]"
  s3 writer put-object --bucket copies --key "$key" --body "$work/other" >/dev/null
  s3 admin get-object --bucket copies --key "$key" --version-id "$version" "$work/got" >/dev/null
  cmp -s "$work/copy" "$work/got" || fail "overwriting a copy under $prefix destroyed it"
done
denied "change the lifecycle" put-bucket-lifecycle-configuration --bucket copies --lifecycle-configuration \
  '{"Rules":[{"ID":"x","Status":"Enabled","Filter":{"Prefix":""},"Expiration":{"Days":1}}]}'
denied "remove the lifecycle" delete-bucket-lifecycle --bucket copies
denied "suspend versioning" put-bucket-versioning --bucket copies --versioning-configuration Status=Suspended
echo "PASS: the writer account uploads and cannot delete"

# Unversioned bucket: expiry of noncurrent versions is not covered here.
s3 admin create-bucket --bucket expiry >/dev/null
rules=$(for prefix in "${!days[@]}"; do
  printf '{"ID":"%s","Status":"Enabled","Filter":{"Prefix":"%s"},"Expiration":{"Days":%s}},' "${prefix%/}" "$prefix" "${days[$prefix]}"
done)
s3 admin put-bucket-lifecycle-configuration --bucket expiry --lifecycle-configuration "{\"Rules\":[${rules%,}]}" >/dev/null

# Moves mtime and crtime of one entry in a "weed shell fs.meta.save" file into the past.
cat >"$work/age.py" <<'PY'
import struct, sys

def varint(b, i):
    n = s = 0
    while True:
        n |= (b[i] & 127) << s
        s, i = s + 7, i + 1
        if b[i - 1] < 128:
            return n, i

def encode(n):
    out = bytearray()
    while n > 127:
        out.append(n & 127 | 128)
        n >>= 7
    return bytes(out) + bytes([n])

def fields(b):
    i = 0
    while i < len(b):
        key, i = varint(b, i)
        assert key & 7 in (0, 2), "unexpected wire type"
        value, i = varint(b, i)
        if key & 7 == 2:
            value, i = b[i:i + value], i + value
        yield key >> 3, key & 7, value

def pack(items):
    return b"".join(encode(n << 3 | w) + (encode(v) if w == 0 else encode(len(v)) + v) for n, w, v in items)

def edit(message, path, change):
    return pack((n, w, v if n != path[0] else edit(v, path[1:], change) if path[1:] else change(v))
                for n, w, v in fields(message))

source, target, seconds = sys.argv[1], sys.argv[2], int(sys.argv[3])
data, out, i, hits = open(source, "rb").read(), bytearray(), 0, 0
while i < len(data):
    size = struct.unpack(">I", data[i:i + 4])[0]
    entry, i = data[i + 4:i + 4 + size], i + 4 + size
    inner = next(v for n, _, v in fields(entry) if n == 2)
    if next(v for n, _, v in fields(inner) if n == 1) == b"copy":
        # FullEntry.entry(2).attributes(4): mtime is field 2, crtime field 6
        for field in (2, 6):
            entry = edit(entry, [2, 4, field], lambda v: v - seconds)
        out += struct.pack(">I", len(entry)) + entry
        hits += 1
assert hits == 1, f"{hits} entries to age"
open(target, "wb").write(out)
PY

# One copy a day past its term and one a day short of it, under every prefix.
age() {
  local directory=$1 period=$2
  s3 admin put-object --bucket expiry --key "$directory/copy" --body "$work/copy" >/dev/null
  shell "fs.meta.save -o /tmp/in.meta /buckets/expiry/$directory" >/dev/null
  docker cp "$container:/tmp/in.meta" "$work/in.meta" >/dev/null
  python3 -B "$work/age.py" "$work/in.meta" "$work/out.meta" $((period * 86400))
  docker cp "$work/out.meta" "$container:/tmp/out.meta" >/dev/null
  shell "fs.meta.load /tmp/out.meta" >/dev/null
}
expected=()
for prefix in "${!days[@]}"; do
  age "${prefix}old" $((days[$prefix] + 1))
  age "${prefix}fresh" $((days[$prefix] - 1))
  expected+=("${prefix}fresh/copy")
done

keys() { s3 admin list-objects-v2 --bucket expiry --query 'Contents[].Key' --output text | tr '\t' '\n' | sort | xargs; }
(($(keys | wc -w) == 2 * ${#days[@]})) || fail "not every test copy was stored"
shell "s3.lifecycle.run-shard -shards 0-15 -s3 localhost:18333 -runtime 20s" >"$work/lifecycle.log"

left=$(keys)
wanted=$(printf '%s\n' "${expected[@]}" | sort | xargs)
[[ $left == "$wanted" ]] || fail "after expiry: $left; expected: $wanted; $(tail -n 5 "$work/lifecycle.log")"
echo "PASS: expired copies are deleted, newer ones stay"
