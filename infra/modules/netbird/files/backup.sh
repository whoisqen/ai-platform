#!/usr/bin/env bash
# Copies the NetBird databases to S3, encrypted; needs upload rights only.
set -euo pipefail
umask 077

etc=${NETBIRD_ETC:-/etc/netbird}
data=${NETBIRD_DATA:-/var/lib/netbird}
now=${NETBIRD_NOW:-now}

die() {
  echo "netbird-backup: $*" >&2
  exit 1
}

bucket=$(sed -n 's/^BUCKET=//p' "$etc/backup.conf")
image=$(sed -n 's/^RCLONE_IMAGE=//p' "$etc/backup.conf")

shopt -s nullglob
dbs=("$data"/*.db)
((${#dbs[@]})) || die "no database in $data"

work=$(mktemp -d "${NETBIRD_TMP:-/var/tmp}/netbird-backup.XXXXXX")
trap 'rm -rf "${work:?}"' EXIT
mkdir "$work/db"
for db in "${dbs[@]}"; do
  copy=$work/db/${db##*/}
  sqlite3 "$db" ".backup '$copy'"
  [[ $(sqlite3 "$copy" 'PRAGMA integrity_check') == ok ]] || die "the copy of ${db##*/} is damaged"
done

name=netbird-$(date -u -d "$now" +%Y%m%dT%H%M%SZ).tar.gz.gpg
tar -C "$work/db" -czf "$work/archive.tar.gz" .
gpg --batch --quiet --pinentry-mode loopback --passphrase-file "$etc/backup.passphrase" \
  --symmetric --cipher-algo AES256 -o "$work/$name" "$work/archive.tar.gz"

# The retention of the bucket goes by prefix: every copy, the first of a day and the first of a week.
tiers=(6h)
if ((10#$(date -u -d "$now" +%H) < 6)); then
  tiers+=(daily)
  if [[ $(date -u -d "$now" +%u) == 1 ]]; then tiers+=(weekly); fi
fi
# The writer may neither read nor delete, so nothing is listed or checked in the bucket.
for tier in "${tiers[@]}"; do
  docker run --rm --env-file "$etc/rclone.env" -v "$work:/work:ro" "$image" \
    copy "/work/$name" ":s3:$bucket/$tier/netbird" \
    --no-check-dest --no-traverse --s3-no-check-bucket --s3-no-head --s3-no-head-object
done
echo "netbird-backup: copied $name to ${tiers[*]}"
