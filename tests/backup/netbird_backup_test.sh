#!/usr/bin/env bash
# Runs the NetBird backup and restore scripts against a directory in place of S3 (003/T021).
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/../.."

fail() {
  echo "FAIL: $*" >&2
  exit 1
}

files=infra/modules/netbird/files
for script in backup.sh restore.sh install.sh; do
  [[ -f $files/$script ]] || fail "$files/$script: missing"
done

mkdir -p .local
work="$(mktemp -d "$PWD/.local/netbird-test.XXXXXX")"
trap 'rm -rf "${work:?}"' EXIT
mkdir -p "$work/bin" "$work/s3" "$work/data" "$work/etc" "$work/tmp"
chmod 700 "$work/tmp"

# docker stands for the rclone container: it copies between a mounted directory and $STUB_S3.
cat >"$work/bin/docker" <<'STUB'
#!/usr/bin/env python3
import os, pathlib, shutil, sys

args = sys.argv[1:]
if args[0] == "compose":
    sys.exit(0)
mount = next((args[i + 1] for i, a in enumerate(args) if a == "-v"), "").split(":")[0]
env_file = next(args[i + 1] for i, a in enumerate(args) if a == "--env-file")
command = args[next(i for i, a in enumerate(args) if "@sha256:" in a) + 1:]
with open(os.environ["STUB_LOG"], "a") as log:
    log.write(f"{pathlib.Path(env_file).name} {' '.join(command)}\n")
if os.environ.get("STUB_FAIL"):
    sys.exit(1)
def remote(path):
    return pathlib.Path(os.environ["STUB_S3"]) / path.removeprefix(":s3:")
if command[0] == "lsf":
    print("\n".join(sorted(p.name for p in remote(command[1]).glob("*"))))
elif command[1].startswith(":s3:"):
    shutil.copy(remote(command[1]), pathlib.Path(mount) / "archive.gpg")
else:
    remote(command[2]).mkdir(parents=True, exist_ok=True)
    shutil.copy(pathlib.Path(mount) / command[1].removeprefix("/work/"), remote(command[2]))
STUB
# sqlite3 is not installed everywhere: the two commands the scripts use, on the library of Python.
cat >"$work/bin/sqlite3" <<'STUB'
#!/usr/bin/env python3
import sqlite3, sys

source = sqlite3.connect(sys.argv[1])
if sys.argv[2].startswith(".backup "):
    target = sqlite3.connect(sys.argv[2].split("'")[1])
    source.backup(target)
    target.close()
else:
    print(source.execute(sys.argv[2]).fetchone()[0])
STUB
chmod +x "$work/bin/"*

printf 'BUCKET=example-backup\nRCLONE_IMAGE=docker.io/rclone/rclone@sha256:%064d\n' 0 >"$work/etc/backup.conf"
printf 'example-passphrase' >"$work/etc/backup.passphrase"
: >"$work/etc/rclone.env"
export PATH="$work/bin:$PATH" STUB_S3=$work/s3 STUB_LOG=$work/docker.log
export NETBIRD_DATA=$work/data NETBIRD_ETC=$work/etc NETBIRD_TMP=$work/tmp GNUPGHOME=$work/tmp

db() { python3 -c 'import sqlite3,sys; c=sqlite3.connect(sys.argv[1]); r=c.execute(sys.argv[2]).fetchall(); c.commit(); print(r)' "$@"; }
backup() { NETBIRD_NOW=$1 bash "$files/backup.sh"; }

if backup 2026-12-29T06:00:00 >/dev/null 2>&1; then fail "a server without a database reports a copy"; fi
db "$work/data/store.db" 'create table peers(name text)' >/dev/null
db "$work/data/store.db" "insert into peers values ('control-record')" >/dev/null

# 2026-12-28 is a Monday.
for now in 2026-12-28T00:00:00 2026-12-29T00:00:00 2026-12-29T06:00:00; do
  backup "$now" >/dev/null || fail "backup failed"
done
count() { find "$work/s3/example-backup/$1netbird" -type f | wc -l; }
[[ $(count 6h/) == 3 && $(count daily/) == 2 && $(count weekly/) == 1 ]] || fail "wrong copies in 6h/, daily/ and weekly/"
if grep -rq control-record "$work/s3"; then fail "the copy is not encrypted"; fi
if grep -Ew '(delete|deletefile|purge|sync|move|moveto|rmdir)' "$work/docker.log"; then fail "the backup uses a command that deletes"; fi
grep -q -- '--s3-no-head ' "$work/docker.log" || fail "the upload needs read access"
if STUB_FAIL=1 backup 2026-12-29T12:00:00 >/dev/null 2>&1; then fail "a failed upload is not reported"; fi
[[ -z $(find "$work/tmp" -name 'netbird-*') ]] || fail "temporary copies are left behind"

# Restore on a new server: only with a read key, and never over existing data.
bash "$files/restore.sh" --if-empty >/dev/null 2>&1 || fail "--if-empty must keep existing data"
rm "$work/data/store.db"
if bash "$files/restore.sh" >/dev/null 2>&1; then fail "restore runs without a read key"; fi
: >"$work/etc/restore.env"
if STUB_FAIL=1 bash "$files/restore.sh" --if-empty >/dev/null 2>&1; then fail "an unreachable bucket is taken for an empty one"; fi
bash "$files/restore.sh" --if-empty >"$work/restore.log" 2>&1 || fail "restore failed: $(cat "$work/restore.log")"
[[ $(db "$work/data/store.db" 'select name from peers') == *control-record* ]] || fail "the control record is lost"
grep -q 'netbird-20261229T060000Z' "$work/restore.log" || fail "not the latest copy"
[[ $(tail -2 "$work/docker.log" | grep -c '^restore.env ') == 2 ]] || fail "restore must use the read key"
rm "$work/data/store.db"
bash "$files/restore.sh" netbird-20261228T000000Z.tar.gz.gpg >/dev/null 2>&1 || fail "restore of a named copy failed"
rm "$work/data/store.db" "$work/s3/example-backup/6h/netbird/"*
if bash "$files/restore.sh" --if-empty >/dev/null 2>&1; then fail "a restore without copies succeeds"; fi

# The six-hour copies are gone after three days: the daily and weekly ones restore too.
bash "$files/restore.sh" daily >"$work/restore.log" 2>&1 || fail "restore of daily/ failed: $(cat "$work/restore.log")"
grep -q 'netbird-20261229T000000Z' "$work/restore.log" || fail "not the latest daily copy"
rm "$work/data/store.db"
bash "$files/restore.sh" weekly/netbird-20261228T000000Z.tar.gz.gpg >/dev/null 2>&1 || fail "restore of a weekly copy failed"
rm "$work/data/store.db"
echo 'RESTORE_COPY=weekly' >>"$work/etc/backup.conf"
bash "$files/restore.sh" --if-empty >"$work/restore.log" 2>&1 || fail "restore of the configured copy failed"
grep -q 'netbird-20261228T000000Z' "$work/restore.log" || fail "the configured copy is ignored"
rm "$work/data/store.db"
if bash "$files/restore.sh" monthly/netbird-20261228T000000Z.tar.gz.gpg >/dev/null 2>&1; then fail "an unknown prefix is accepted"; fi

# The read key is removed once the first boot is through (install.sh is not run here: it needs root).
awk '/netbird-restore --if-empty/ { seen = 1 } seen && $0 == "rm -f /etc/netbird/restore.env" { ok = 1 } END { exit !ok }' \
  "$files/install.sh" || fail "install.sh keeps the read key"
echo "PASS: NetBird backup and restore"
