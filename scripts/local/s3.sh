#!/usr/bin/env bash
# Backup storage outside the cluster: start | address | endpoint; PROFILE is local, local-lite or ci
set -euo pipefail
umask 077

repo=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
profile=${PROFILE:-local}
case $profile in
  local | local-lite) default_cluster=ai-platform-local ;;
  ci) default_cluster=ai-platform-ci ;;
  *) echo "unknown PROFILE: $profile (local, local-lite, ci)" >&2; exit 1 ;;
esac
cluster=${AIP_CLUSTER:-$default_cluster}
cache=${AIP_CACHE:-ai-platform}
name=$cluster-s3
volume=$cache-s3
image=docker.io/chrislusf/seaweedfs:4.59@sha256:99e4fa17c0e5e449e75faa67957a6216b4c342f9c5ab868474c25d5f028c3aef
# keys live next to the other caches: down keeps them, purge removes them
dir=$repo/.local/cache/$cache/s3
bucket=backups
retention=$repo/infra/modules/storage/retention.tf
# the access log has its own bucket and key (004 T010)
log_bucket=access-log
log_retention=$repo/infra/modules/storage/access-log.tf
# seconds between two expiry passes, read when the container is created
interval=${AIP_S3_EXPIRY_INTERVAL:-3600}

die() { echo "s3.sh: $*" >&2; exit 1; }

# the backup jobs use this address, so it stays the same between runs
address() {
  local subnet
  subnet=$(docker network inspect "$cluster" --format '{{range .IPAM.Config}}{{.Subnet}}{{end}}' 2>/dev/null) ||
    die "network $cluster does not exist, run make local first"
  [[ $subnet == *.0/24 ]] || die "network $cluster must be a /24, got $subnet"
  echo "${subnet%.0/24}.232:8333"
}

# published on 127.0.0.1 only, for the administrator and the restore check
endpoint() {
  docker port "$name" 8333/tcp 2>/dev/null || die "$name is not running, run s3.sh start"
}

# adds only the missing roles, so the keys of an existing cache never change
keys() {
  local role
  for role in ADMIN WRITER READER LOGGER; do
    ! grep -qs "^${role}_KEY=" "$dir/keys.env" || continue
    {
      [[ ! -f $dir/keys.env ]] || cat "$dir/keys.env"
      printf '%s_KEY=%s\n%s_SECRET=%s\n' "$role" "$(openssl rand -hex 10)" "$role" "$(openssl rand -hex 24)"
    } >"$dir/keys.env.part"
    mv "$dir/keys.env.part" "$dir/keys.env"
  done
}

# The S3 gRPC port deletes objects and adds identities without S3 keys, so all gRPC needs a client certificate
certificate() {
  [[ -f $dir/tls.crt ]] && return
  openssl req -x509 -newkey rsa:2048 -nodes -days 3650 -subj /CN=localhost \
    -addext 'subjectAltName=DNS:localhost,IP:127.0.0.1' -addext 'extendedKeyUsage=serverAuth,clientAuth' \
    -keyout "$dir/tls.key" -out "$dir/tls.crt.part" 2>/dev/null || die "cannot create the gRPC certificate"
  mv "$dir/tls.crt.part" "$dir/tls.crt"
}

configuration() {
  local role resources prefix
  printf '[grpc]\nca = "/etc/seaweedfs/tls.crt"\n' >"$dir/security.toml"
  for role in master volume filer s3 client; do
    printf '[grpc.%s]\ncert = "/etc/seaweedfs/tls.crt"\nkey = "/etc/seaweedfs/tls.key"\n' "$role"
  done >>"$dir/security.toml"

  # shellcheck source=/dev/null
  source "$dir/keys.env"
  resources=$(for prefix in "${prefixes[@]}"; do printf '\\"arn:aws:s3:::%s/%s*\\",' "$bucket" "$prefix"; done)
  # a "Write" action of SeaweedFS includes delete, so the writer gets a policy with PutObject only
  cat >"$dir/s3.json" <<JSON
{"identities": [
  {"name": "admin", "credentials": [{"accessKey": "$ADMIN_KEY", "secretKey": "$ADMIN_SECRET"}], "actions": ["Admin", "Read", "Write", "List"]},
  {"name": "writer", "credentials": [{"accessKey": "$WRITER_KEY", "secretKey": "$WRITER_SECRET"}], "actions": [], "policyNames": ["upload"]},
  {"name": "reader", "credentials": [{"accessKey": "$READER_KEY", "secretKey": "$READER_SECRET"}], "actions": ["Read:$bucket", "List:$bucket"]},
  {"name": "logger", "credentials": [{"accessKey": "$LOGGER_KEY", "secretKey": "$LOGGER_SECRET"}], "actions": [], "policyNames": ["append"]}],
 "policies": [{"name": "upload", "content": "{\"Version\":\"2012-10-17\",\"Statement\":[{\"Effect\":\"Allow\",\"Action\":[\"s3:PutObject\"],\"Resource\":[${resources%,}]}]}"},
  {"name": "append", "content": "{\"Version\":\"2012-10-17\",\"Statement\":[{\"Effect\":\"Allow\",\"Action\":[\"s3:PutObject\"],\"Resource\":[\"arn:aws:s3:::$log_bucket/access-log/*\"]}]}"}]}
JSON
}

# retention.tf is the single source of the periods (FR-005, FR-006)
read_retention() {
  local prefix period
  prefixes=() periods=()
  while read -r prefix period; do
    prefixes+=("$prefix")
    periods+=("$period")
  done < <(sed -n 's/^ *"\([a-z0-9]*\/\)" *= *\([0-9]*\)$/\1 \2/p' "$retention")
  noncurrent=$(sed -n '/^variable "backup_noncurrent_days"/,/^}/s/^ *default *= *\([0-9]*\)$/\1/p' "$retention")
  [[ ${#prefixes[@]} -gt 0 && -n $noncurrent ]] || die "cannot read the retention periods from $retention"
  log_days=$(sed -n '/^variable "access_log_retention_days"/,/^}/s/^ *default *= *\([0-9]*\)$/\1/p' "$log_retention")
  [[ -n $log_days ]] || die "cannot read the retention period from $log_retention"
}

lifecycle() {
  local i
  printf '<LifecycleConfiguration>'
  for i in "${!prefixes[@]}"; do
    printf '<Rule><ID>expire-%s</ID><Status>Enabled</Status><Filter><Prefix>%s</Prefix></Filter>' "${prefixes[i]%/}" "${prefixes[i]}"
    printf '<Expiration><Days>%s</Days></Expiration>' "${periods[i]}"
    printf '<NoncurrentVersionExpiration><NoncurrentDays>%s</NoncurrentDays></NoncurrentVersionExpiration></Rule>' "$noncurrent"
  done
  printf '<Rule><ID>remove-delete-markers</ID><Status>Enabled</Status><Filter><Prefix></Prefix></Filter>'
  printf '<Expiration><ExpiredObjectDeleteMarker>true</ExpiredObjectDeleteMarker></Expiration></Rule></LifecycleConfiguration>'
}

# overwritten records are kept as long as current ones
log_lifecycle() {
  printf '<LifecycleConfiguration><Rule><ID>expire-access-log</ID><Status>Enabled</Status><Filter><Prefix>access-log/</Prefix></Filter>'
  printf '<Expiration><Days>%s</Days></Expiration>' "$log_days"
  printf '<NoncurrentVersionExpiration><NoncurrentDays>%s</NoncurrentDays></NoncurrentVersionExpiration></Rule>' "$log_days"
  printf '<Rule><ID>remove-delete-markers</ID><Status>Enabled</Status><Filter><Prefix></Prefix></Filter>'
  printf '<Expiration><ExpiredObjectDeleteMarker>true</ExpiredObjectDeleteMarker></Expiration></Rule></LifecycleConfiguration>'
}

# signed request of the administrator; the key goes through stdin, not the process arguments
admin() { # path curl-arguments...
  local path=$1
  shift
  # shellcheck source=/dev/null
  source "$dir/keys.env"
  printf 'user = "%s:%s"\n' "$ADMIN_KEY" "$ADMIN_SECRET" |
    curl -sS -K - --aws-sigv4 aws:amz:us-east-1:s3 "$@" "http://$(endpoint)/$path"
}

# a fatal line comes before a long goroutine dump, so errors are shown apart from the tail
container_log() {
  local log
  log=$(docker logs "$name" 2>&1) || true
  echo "== $name: errors" >&2
  grep -E '^[EF][0-9]{4} ' <<<"$log" | tail -n 20 >&2 || true
  echo "== $name: last lines" >&2
  tail -n 20 <<<"$log" >&2
}

apply_bucket() { # bucket lifecycle
  local bucket=$1 body=$2 code
  for _ in $(seq 60); do
    code=$(admin "$bucket" -o /dev/null -w '%{http_code}' -X PUT 2>/dev/null) || code=000
    # 409: the bucket exists
    [[ $code != 200 && $code != 409 ]] || break
    [[ $(docker container inspect "$name" --format '{{.State.Running}}') == true ]] || break
    sleep 1
  done
  if [[ $code != 200 && $code != 409 ]]; then
    container_log
    die "cannot create the bucket (HTTP $code), see docker logs $name"
  fi
  admin "$bucket?versioning" --fail-with-body -X PUT \
    --data-binary '<VersioningConfiguration><Status>Enabled</Status></VersioningConfiguration>' >/dev/null ||
    die "cannot enable versioning"
  admin "$bucket?lifecycle" --fail-with-body -X PUT -H "Content-MD5: $(printf '%s' "$body" | openssl md5 -binary | base64)" \
    --data-binary "$body" >/dev/null || die "cannot set the retention rules"
}

apply_retention() {
  apply_bucket "$bucket" "$(lifecycle)"
  apply_bucket "$log_bucket" "$(log_lifecycle)"
}

start() {
  local ip user
  ip=$(address)
  ip=${ip%:*}
  [[ $interval =~ ^[0-9]+$ ]] || die "AIP_S3_EXPIRY_INTERVAL must be a number of seconds: $interval"
  read_retention
  mkdir -p "$dir"
  chmod 700 "$dir"
  keys
  certificate
  configuration
  # the server reads the configuration and owns the data as the current user
  user=$(id -u):$(id -g)
  if docker container inspect "$name" >/dev/null 2>&1; then
    docker start "$name" >/dev/null
  else
    docker volume create --label "ai-platform.cache=$cache" "$volume" >/dev/null
    # the image ships directories in /data owned by its own user, which the volume inherits
    docker run --rm --network none --user 0 -v "$volume:/data" --entrypoint chown "$image" -R "$user" /data
    # only S3 listens outside loopback; expiry is a pass of the lifecycle worker in a loop next to the server
    # shellcheck disable=SC2016
    docker run -d --name "$name" --network "$cluster" --ip "$ip" -p 127.0.0.1::8333 --memory 512m --user "$user" \
      --read-only --cap-drop ALL --security-opt no-new-privileges --tmpfs /tmp \
      --label "ai-platform.cache=$cache" --label "ai-platform.cluster=$cluster" \
      -v "$volume:/data" -v "$dir:/etc/seaweedfs:ro" -w /data -e HOME=/tmp -e "EXPIRY_INTERVAL=$interval" \
      --entrypoint sh "$image" -c '
        (cd /tmp
         sleep 15
         while true; do
           echo "s3.lifecycle.run-shard -shards 0-15 -s3 localhost:18333 -runtime 60s" | weed shell 2>&1
           sleep "$EXPIRY_INTERVAL"
         done) &
        exec weed -logtostderr=true server -dir=/data -volume.max=0 -master.volumeSizeLimitMB=1024 \
          -ip=127.0.0.1 -ip.bind=127.0.0.1 -s3 -s3.ip.bind=0.0.0.0 -s3.config=/etc/seaweedfs/s3.json \
          -s3.iam=false -s3.port.iceberg=0 -s3.port.lance=0' >/dev/null
  fi
  apply_retention
}

case ${1:-} in
  start) start ;;
  address) address ;;
  endpoint) endpoint ;;
  *) die "usage: s3.sh start | address | endpoint" ;;
esac
