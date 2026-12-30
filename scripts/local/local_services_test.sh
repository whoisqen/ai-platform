#!/usr/bin/env bash
# Run: make test-local-services (needs Docker and talosctl; no cluster, uses its own Docker network)
set -euo pipefail

repo=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
export PROFILE=local
export AIP_CLUSTER=${AIP_CLUSTER:-ai-platform-svc-test}
export AIP_CACHE=${AIP_CACHE:-ai-platform-svc-test}
export AIP_DIR=$repo/.local/$AIP_CLUSTER
subnet=${AIP_TEST_SUBNET:-10.231.57.0/24}
prefix=${subnet%.*}
git_sh=$repo/scripts/local/git.sh
registry_sh=$repo/scripts/local/registry.sh
s3_sh=$repo/scripts/local/s3.sh
export AIP_S3_EXPIRY_INTERVAL=10
# the node side of the network is played by containers with git and wget
client_git=quay.io/argoproj/argocd:v3.6.7@sha256:a7a33ec4006a976e962585ba7333777e5c065ba92e7860b4d5f8a91f6e826910
# the backup jobs upload with this image
rclone=$(sed -n 's/^ *upload: *\(.*rclone.*\)$/\1/p' "$repo/platform/data/backup/values.yaml")
busybox=docker.io/library/busybox:1.37@sha256:5b0da975d434fb4475a57a353c505122dffbe8b066b7414a3a4391e20bc41028

fail() { echo "FAIL: $*" >&2; exit 1; }
ok() { echo "ok: $*"; }
containers() { docker ps -aq --filter "label=ai-platform.cluster=$AIP_CLUSTER" | sort; }
volumes() { docker volume ls -q --filter "label=ai-platform.cache=$AIP_CACHE" | sort; }
on_network() { docker run --rm --network "$AIP_CLUSTER" "$@"; }
network() {
  docker network create --subnet "$subnet" --label talos.owned=true --label "talos.cluster.name=$AIP_CLUSTER" "$AIP_CLUSTER" >/dev/null
}

[[ -x $git_sh ]] || fail "scripts/local/git.sh is missing"
[[ -x $registry_sh ]] || fail "scripts/local/registry.sh is missing"
[[ -x $s3_sh ]] || fail "scripts/local/s3.sh is missing"
command -v aws >/dev/null || fail "the aws CLI is required"
[[ -z $(containers)$(volumes) ]] || fail "leftovers of $AIP_CLUSTER exist"
! docker network inspect "$AIP_CLUSTER" >/dev/null 2>&1 || fail "network $AIP_CLUSTER already exists"

work=$(mktemp -d)
pushed_tag=
cleanup() {
  status=$?
  [[ -z $pushed_tag ]] || docker rmi "$pushed_tag" >/dev/null 2>&1 || true
  "$repo/scripts/local/purge.sh" >"$work/cleanup.log" 2>&1 || cat "$work/cleanup.log" >&2
  rm -rf "${work:?}"
  exit "$status"
}
trap cleanup EXIT

! "$git_sh" start >/dev/null 2>&1 || fail "git.sh starts without the cluster network"
! "$registry_sh" start >/dev/null 2>&1 || fail "registry.sh starts without the cluster network"
! "$s3_sh" start >/dev/null 2>&1 || fail "s3.sh starts without the cluster network"
ok "all need the cluster network"
network

"$git_sh" start
"$registry_sh" start
"$s3_sh" start
ids=$(containers)
[[ $(wc -l <<<"$ids") -eq 4 ]] || fail "expected 4 containers, got: $ids"
"$git_sh" start
"$registry_sh" start
"$s3_sh" start
[[ $(containers) == "$ids" ]] || fail "a repeated start recreated containers"
ok "start is idempotent"

for id in $ids; do
  [[ -z $(docker inspect "$id" --format '{{index .Config.Labels "talos.cluster.name"}}') ]] || fail "a service is labeled as a Talos node"
  [[ $(docker inspect "$id" --format '{{.Config.Image}}') == *@sha256:* ]] || fail "an image is not pinned by digest"
  while read -r address; do
    [[ -z $address || $address == 127.0.0.1 ]] || fail "a port is published on $address"
  done < <(docker inspect "$id" --format '{{range .NetworkSettings.Ports}}{{range .}}{{println .HostIp}}{{end}}{{end}}')
done
[[ $(volumes | tr '\n' ' ') == "$AIP_CACHE-git $AIP_CACHE-registry $AIP_CACHE-s3 " ]] || fail "unexpected volumes: $(volumes)"
ok "pinned images, no public ports, own names and labels"

# S3: the writer only uploads, only the S3 port answers, expiry runs on its own
s3_name=$AIP_CLUSTER-s3
keys_file=$repo/.local/cache/$AIP_CACHE/s3/keys.env
[[ $(stat -c %a "$keys_file") == 600 ]] || fail "S3 keys are readable by others"
# shellcheck source=/dev/null
source "$keys_file"
s3() { # admin|writer|reader s3api-arguments...
  local id secret
  case $1 in
    admin) id=$ADMIN_KEY secret=$ADMIN_SECRET ;;
    writer) id=$WRITER_KEY secret=$WRITER_SECRET ;;
    reader) id=$READER_KEY secret=$READER_SECRET ;;
  esac
  shift
  AWS_ACCESS_KEY_ID=$id AWS_SECRET_ACCESS_KEY=$secret AWS_DEFAULT_REGION=us-east-1 AWS_CONFIG_FILE=/dev/null \
    AWS_SHARED_CREDENTIALS_FILE=/dev/null aws --endpoint-url "http://$("$s3_sh" endpoint)" s3api "$@"
}
denied() { # what identity arguments...
  local what=$1
  shift
  s3 "$@" >"$work/denied.log" 2>&1 || true
  grep -q AccessDenied "$work/denied.log" || fail "not denied: $what: $(head -c 300 "$work/denied.log")"
}
[[ $("$s3_sh" address) == "$prefix.232:8333" ]] || fail "unexpected S3 address: $("$s3_sh" address)"
[[ $("$s3_sh" endpoint) == 127.0.0.1:* ]] || fail "S3 is published outside 127.0.0.1"
echo copy >"$work/copy"
echo other >"$work/other"
version=$(s3 writer put-object --bucket backups --key 6h/kept --body "$work/copy" --query VersionId --output text)
[[ -n $version && $version != None ]] || fail "the bucket is not versioned"
for prefix_name in daily weekly openbao; do
  s3 writer put-object --bucket backups --key "$prefix_name/kept" --body "$work/copy" >/dev/null
done
denied "write outside the backup prefixes" writer put-object --bucket backups --key other/x --body "$work/copy"
denied "delete" writer delete-object --bucket backups --key 6h/kept
denied "delete a version" writer delete-object --bucket backups --key 6h/kept --version-id "$version"
denied "batch delete" writer delete-objects --bucket backups --delete 'Objects=[{Key=6h/kept}]'
denied "read" writer get-object --bucket backups --key 6h/kept "$work/got"
denied "list" writer list-objects-v2 --bucket backups
denied "change the lifecycle" writer put-bucket-lifecycle-configuration --bucket backups --lifecycle-configuration \
  '{"Rules":[{"ID":"x","Status":"Enabled","Filter":{"Prefix":""},"Expiration":{"Days":1}}]}'
denied "remove the lifecycle" writer delete-bucket-lifecycle --bucket backups
denied "suspend versioning" writer put-bucket-versioning --bucket backups --versioning-configuration Status=Suspended
s3 writer put-object --bucket backups --key 6h/kept --body "$work/other" >/dev/null
s3 reader get-object --bucket backups --key 6h/kept --version-id "$version" "$work/got" >/dev/null
cmp -s "$work/copy" "$work/got" || fail "overwriting destroyed the copy"
# the client of the backup charts, with their flags, in one part and in several
rclone_upload() { # file-directory extra-flags...
  local source=$1
  shift
  RCLONE_S3_ACCESS_KEY_ID=$WRITER_KEY RCLONE_S3_SECRET_ACCESS_KEY=$WRITER_SECRET \
    on_network -v "$source:/work:ro" -e RCLONE_CONFIG=/dev/null -e RCLONE_S3_PROVIDER=Other \
    -e "RCLONE_S3_ENDPOINT=http://$("$s3_sh" address)" -e RCLONE_S3_ACCESS_KEY_ID -e RCLONE_S3_SECRET_ACCESS_KEY \
    "$rclone" copy /work ":s3:backups/6h/rclone" --no-check-dest --no-traverse --s3-no-check-bucket --s3-no-head --s3-no-head-object "$@"
}
mkdir -m 755 "$work/small" "$work/large"
echo small >"$work/small/small.dump"
head -c 12000000 /dev/urandom >"$work/large/large.dump"
chmod 644 "$work/small/small.dump" "$work/large/large.dump"
chmod 755 "$work"
rclone_upload "$work/small" || fail "rclone cannot upload with the writer key"
rclone_upload "$work/large" --s3-upload-cutoff 5M --s3-chunk-size 5M || fail "rclone cannot upload in parts with the writer key"
chmod 700 "$work"
for file in small/small.dump large/large.dump; do
  s3 reader get-object --bucket backups --key "6h/rclone/${file#*/}" "$work/got" >/dev/null
  cmp -s "$work/$file" "$work/got" || fail "${file#*/} differs after the upload"
done
[[ $(s3 reader head-object --bucket backups --key 6h/rclone/large.dump --query ETag --output text) == *-* ]] ||
  fail "large.dump was not uploaded in parts"
denied "delete an uploaded dump" writer delete-object --bucket backups --key 6h/rclone/large.dump
ok "S3: rclone uploads with the writer key in one part and in several"
denied "delete by the reader" reader delete-object --bucket backups --key 6h/kept
ok "S3: the writer uploads and cannot delete, read or reconfigure"

rules=$(s3 admin get-bucket-lifecycle-configuration --bucket backups \
  --query 'Rules[?Filter.Prefix].[Filter.Prefix,Expiration.Days,NoncurrentVersionExpiration.NoncurrentDays]' --output text |
  sort | tr '\t\n' '  ' | xargs)
[[ $rules == "6h/ 3 7 daily/ 14 7 openbao/ 14 7 weekly/ 56 7" ]] || fail "unexpected retention rules: $rules"
ok "S3: retention rules of retention.tf are applied"

[[ $(on_network "$busybox" wget -S -O /dev/null "http://$("$s3_sh" address)/backups/6h/kept" 2>&1) == *" 403 "* ]] ||
  fail "an anonymous request is not denied"
listening=$(docker exec "$s3_name" netstat -ltn | awk '$1 ~ /^tcp/ {print $4}' | grep -v '^127\.' | sed 's/.*://' | sort -n | xargs)
[[ $listening == "8333 18333" ]] || fail "ports listening outside loopback: $listening"
# the S3 gRPC port can delete without S3 keys, so it must demand a client certificate
reply=$( (sleep 2) | openssl s_client -connect "$prefix.232:18333" -alpn h2 2>&1 || true)
grep -qi "certificate required" <<<"$reply" || fail "the S3 gRPC port accepts a client without a certificate"
ok "S3: only the signed API answers the network"

# one copy older than its term, one younger, one replaced long ago
cat >"$work/age.py" <<'PY'
"""Shifts the times of every entry in a "weed shell fs.meta.save" file into the past."""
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
        value, i = varint(b, i)
        if key & 7 == 2:
            value, i = b[i:i + value], i + value
        yield key >> 3, key & 7, value

def pack(items):
    return b"".join(encode(n << 3 | w) + (encode(v) if w == 0 else encode(len(v)) + v) for n, w, v in items)

def edit(message, change):
    return pack((n, w, change[n](v) if n in change else v) for n, w, v in fields(message))

source, target, seconds = sys.argv[1], sys.argv[2], int(sys.argv[3])

def back(value):
    # a stored time, in seconds or nanoseconds
    old = int(value)
    return str(old - seconds * (10**9 if old > 10**14 else 1)).encode()

def extended(value):
    name = next(v for n, _, v in fields(value) if n == 1).lower()
    return edit(value, {2: back}) if b"mtime" in name or b"noncurrent" in name else value

# FullEntry.entry(2): attributes(4) holds mtime(2) and crtime(6), extended(5) is a map
times = {n: lambda v: v - seconds for n in (2, 6)}
entry = {4: lambda v: edit(v, times), 5: extended}

data, out, i = open(source, "rb").read(), bytearray(), 0
while i < len(data):
    size = struct.unpack(">I", data[i:i + 4])[0]
    full, i = data[i + 4:i + 4 + size], i + 4 + size
    full = edit(full, {2: lambda v: edit(v, entry)})
    out += struct.pack(">I", len(full)) + full
open(target, "wb").write(out)
PY
shell() { echo "$1" | docker exec -i "$s3_name" sh -c 'cd /tmp && weed shell 2>&1'; }
age() { # key days
  shell "fs.meta.save -o /tmp/in.meta /buckets/backups/$1" >/dev/null
  docker exec "$s3_name" cat /tmp/in.meta >"$work/in.meta"
  python3 -I -B "$work/age.py" "$work/in.meta" "$work/out.meta" $(($2 * 86400))
  docker exec -i "$s3_name" sh -c 'cat >/tmp/out.meta' <"$work/out.meta"
  shell "fs.meta.load /tmp/out.meta" >/dev/null
}
s3 writer put-object --bucket backups --key 6h/old/copy --body "$work/copy" >/dev/null
s3 writer put-object --bucket backups --key 6h/fresh/copy --body "$work/copy" >/dev/null
replaced=$(s3 writer put-object --bucket backups --key daily/over/copy --body "$work/copy" --query VersionId --output text)
s3 writer put-object --bucket backups --key daily/over/copy --body "$work/other" >/dev/null
[[ -n $replaced ]] || fail "no version id"
age 6h/old 4
age 6h/fresh 2
age daily/over 8
listed() { s3 admin list-objects-v2 --bucket backups --query 'Contents[].Key' --output text | tr '\t' '\n'; }
versions() { s3 admin list-object-versions --bucket backups --prefix daily/over/ --query 'Versions[].VersionId' --output text; }
deadline=$((SECONDS + 180))
while grep -qx 6h/old/copy <<<"$(listed)" || [[ $(versions) == *"$replaced"* ]]; do
  ((SECONDS < deadline)) || fail "expiry did not run: $(listed | xargs); versions: $(versions)"
  sleep 5
done
grep -qx 6h/fresh/copy <<<"$(listed)" || fail "a copy inside its term is gone"
# a backup name is never reused: the expired copy must also lose its data and then its delete marker
remaining() { s3 admin list-object-versions --bucket backups --prefix 6h/old/ --query '[Versions,DeleteMarkers][][].VersionId' --output text | sed 's/None//g'; }
[[ -n $(remaining) ]] || fail "an expired copy must stay recoverable for the noncurrent days"
age 6h/old 8
deadline=$((SECONDS + 180))
while [[ -n $(remaining) ]]; do
  ((SECONDS < deadline)) || fail "data of an expired copy stays: $(s3 admin list-object-versions --bucket backups --prefix 6h/old/ --output json)"
  sleep 5
done
ok "S3: expired and long-replaced copies are removed unattended"

# git: push from the host, read from the network
src=$work/src
git init -q -b main "$src"
commit() { git -C "$src" -c user.name=test -c user.email=test@example.invalid commit -q --allow-empty -m "$1"; }
commit first
export AIP_GIT_SOURCE=$src
"$git_sh" push
url=$("$git_sh" url)
[[ $url == "git://$prefix."*/ai-platform.git ]] || fail "unexpected url: $url"
remote_sha() { on_network --entrypoint git "$client_git" ls-remote "$url" "refs/heads/$1" | cut -f1; }
[[ $(remote_sha main) == $(git -C "$src" rev-parse HEAD) ]] || fail "the pushed commit is not readable from the network"
commit second
"$git_sh" push HEAD feature/x
[[ $(remote_sha feature/x) == $(git -C "$src" rev-parse HEAD) ]] || fail "push of a named branch failed"
subject=$(on_network --entrypoint sh "$client_git" -c "git clone -q -b feature/x $url /tmp/c && git -C /tmp/c log -1 --format=%s")
[[ $subject == second ]] || fail "clone from the network failed"
! on_network --entrypoint sh "$client_git" -c \
  "git clone -q $url /tmp/c && git -C /tmp/c push -q origin HEAD:refs/heads/intruder" >/dev/null 2>&1 || fail "push over the network succeeded"
[[ -z $(remote_sha intruder) ]] || fail "the network client created a branch"
ok "git: host pushes, the network only reads"

# registry: push from the host, read from the network
address=$("$registry_sh" address)
push_address=$("$registry_sh" push-address)
[[ $address == "$prefix."*:5000 ]] || fail "unexpected address: $address"
[[ $push_address == 127.0.0.1:* ]] || fail "unexpected push address: $push_address"
docker image inspect "$busybox" >/dev/null 2>&1 || docker pull -q "$busybox" >/dev/null
pushed_tag=$push_address/aip-test/busybox:t1
docker tag "$busybox" "$pushed_tag"
digest=$(docker push "$pushed_tag" | sed -n 's/.*digest: \(sha256:[0-9a-f]*\).*/\1/p')
[[ -n $digest ]] || fail "push did not report a digest"
accept='Accept: application/vnd.oci.image.index.v1+json,application/vnd.oci.image.manifest.v1+json,application/vnd.docker.distribution.manifest.list.v2+json,application/vnd.docker.distribution.manifest.v2+json'
manifest_digest() {
  on_network "$busybox" sh -c "wget -qO- --header '$accept' http://$address/v2/aip-test/busybox/manifests/$digest | sha256sum" | cut -d' ' -f1
}
[[ sha256:$(manifest_digest) == "$digest" ]] || fail "the pushed image is not readable from the network"
upload=$(on_network "$busybox" wget -S -O /dev/null --post-data= "http://$address/v2/aip-test/busybox/blobs/uploads/" 2>&1 || true)
grep -q ' 405 ' <<<"$upload" || fail "upload over the network is not rejected: $upload"
ok "registry: host pushes by 127.0.0.1, the network only reads by digest"

# the patch must be accepted by Talos
"$registry_sh" mirror-patch >"$work/mirror.yaml"
grep -qx "name: $address" "$work/mirror.yaml" || fail "mirror patch does not name $address"
talosctl gen config test "https://$prefix.2:6443" --config-patch "@$work/mirror.yaml" --output "$work/talos" >"$work/gen.log" 2>&1 ||
  { cat "$work/gen.log" >&2; fail "Talos rejects the mirror patch"; }
talosctl validate --config "$work/talos/worker.yaml" --mode container >/dev/null || fail "Talos config with the mirror is invalid"
grep -q "http://$address" "$work/talos/worker.yaml" || fail "mirror is missing in the node config"
# shellcheck disable=SC2016
for call in '"$repo/scripts/local/git.sh" start' '"$repo/scripts/local/registry.sh" start' '"$repo/scripts/local/s3.sh" start' '--config-patch "@$dir/local-registry.yaml"'; do
  grep -qF -- "$call" "$repo/scripts/local/up.sh" || fail "up.sh does not contain $call"
done
ok "Talos accepts the mirror patch and up.sh uses it"

# down keeps the data, purge removes it
"$repo/scripts/local/down.sh"
[[ -z $(containers) ]] || fail "containers remain after down"
! docker network inspect "$AIP_CLUSTER" >/dev/null 2>&1 || fail "network remains after down"
[[ $(volumes | wc -l) -eq 3 ]] || fail "down changed the volumes"
network
"$git_sh" start
"$registry_sh" start
"$s3_sh" start
s3 reader get-object --bucket backups --key 6h/kept --version-id "$version" "$work/got" >/dev/null
cmp -s "$work/copy" "$work/got" || fail "S3 data or keys are lost after down"
[[ $(remote_sha feature/x) == $(git -C "$src" rev-parse HEAD) ]] || fail "git data is lost after down"
[[ sha256:$(manifest_digest) == "$digest" ]] || fail "registry data is lost after down"
ok "down removes containers and keeps data"
"$repo/scripts/local/purge.sh"
[[ -z $(containers)$(volumes) ]] || fail "containers or volumes remain after purge"
[[ ! -e $keys_file ]] || fail "S3 keys remain after purge"
ok "purge removes the data"
echo "PASS"
