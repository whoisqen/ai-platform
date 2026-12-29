#!/usr/bin/env bash
# Puts the NetBird databases back from a copy in S3: restore.sh [--if-empty] [[6h|daily|weekly/]copy name | 6h|daily|weekly].
set -euo pipefail
umask 077

etc=${NETBIRD_ETC:-/etc/netbird}
data=${NETBIRD_DATA:-/var/lib/netbird}

die() {
  echo "netbird-restore: $*" >&2
  exit 1
}

if_empty=
if [[ ${1:-} == --if-empty ]]; then
  if_empty=1
  shift
fi
shopt -s nullglob
dbs=("$data"/*.db)
if [[ -n $if_empty ]] && ((${#dbs[@]})); then
  echo "netbird-restore: a database exists, nothing to restore"
  exit 0
fi

# The read key exists only when a restore was asked for.
[[ -f $etc/restore.env ]] || die "no read key in $etc/restore.env"
bucket=$(sed -n 's/^BUCKET=//p' "$etc/backup.conf")
image=$(sed -n 's/^RCLONE_IMAGE=//p' "$etc/backup.conf")

work=$(mktemp -d "${NETBIRD_TMP:-/var/tmp}/netbird-restore.XXXXXX")
trap 'rm -rf "${work:?}"' EXIT

wanted=${1:-$(sed -n 's/^RESTORE_COPY=//p' "$etc/backup.conf")}
tier=6h
name=
case $wanted in
  "") ;;
  6h | daily | weekly) tier=$wanted ;;
  6h/* | daily/* | weekly/*)
    tier=${wanted%%/*}
    name=${wanted#*/}
    ;;
  *) name=$wanted ;;
esac
[[ -z $name || $name =~ ^netbird-[0-9]{8}T[0-9]{6}Z\.tar\.gz\.gpg$ ]] || die "not a copy: $wanted"
if [[ -z $name ]]; then
  list=$(docker run --rm --env-file "$etc/restore.env" "$image" lsf ":s3:$bucket/$tier/netbird") || die "cannot list the copies"
  name=$(grep -E '^netbird-[0-9]{8}T[0-9]{6}Z\.tar\.gz\.gpg$' <<<"$list" | sort | tail -1 || true)
  [[ -n $name ]] || die "no copy in $bucket/$tier/netbird"
fi
docker run --rm --env-file "$etc/restore.env" -v "$work:/work" "$image" \
  copyto ":s3:$bucket/$tier/netbird/$name" /work/archive.gpg || die "cannot download $name"

gpg --batch --quiet --pinentry-mode loopback --passphrase-file "$etc/backup.passphrase" \
  -o "$work/archive.tar.gz" --decrypt "$work/archive.gpg"
mkdir "$work/db"
tar -C "$work/db" -xzf "$work/archive.tar.gz"
restored=("$work/db"/*.db)
((${#restored[@]})) || die "$name holds no database"
for db in "${restored[@]}"; do
  [[ $(sqlite3 "$db" 'PRAGMA integrity_check') == ok ]] || die "${db##*/} in $name is damaged"
done

compose=$etc/compose.yaml
if [[ -f $compose ]]; then docker compose -f "$compose" stop netbird-server; fi
mkdir -p "$data"
# What is replaced is moved aside, with its journals: a stale journal would damage the restored file.
present=("$data"/*.db "$data"/*.db-wal "$data"/*.db-shm)
if ((${#present[@]})); then
  aside=$(mktemp -d "$data/replaced.XXXXXX")
  mv "${present[@]}" "$aside/"
  echo "netbird-restore: the previous files are in $aside"
fi
for db in "${restored[@]}"; do
  install -m 600 "$db" "$data/${db##*/}"
done
if [[ -f $compose && -z $if_empty ]]; then docker compose -f "$compose" start netbird-server; fi
echo "netbird-restore: restored $tier/netbird/$name"
