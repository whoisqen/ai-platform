#!/usr/bin/env bash
# Restores one copy of each kind into a second cluster with the runbook commands and checks control records (004 T018).
# Offline: needs PostgreSQL server binaries. Live: AIP_LIVE=1, KUBECONFIG, AIP_COPIES and AIP_CONTROL (see below).
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/../.."

runbook=docs/runbooks/disaster-recovery.md
jobs=platform/data/backup/templates
# kind:file suffix:runbook section; MongoDB against a real server is in restore_mongo_test.sh, NetBird in netbird_backup_test.sh
kinds=(postgres:dump:'Restore a PostgreSQL dump' openbao:snap:'Restore the OpenBao snapshot' mongodb:archive.gz:'Restore the MongoDB dump')

fail() {
  echo "FAIL: $*" >&2
  exit 1
}

# a new kind of copy in the charts must get a restore here
found=$(grep -rhE 'name: PREFIX' platform/data/*/*.yaml platform/data/*/templates |
  sed -E 's/.*value: "?//; s/\{\{[^}]*\}\}\///; s/[/"}].*//' | sort -u | tr '\n' ' ')
[[ $found == "mongodb openbao postgres " ]] || fail "kinds of copies changed: $found"

# prints the script of a container of a chart template
job_script() { # file container
  python3 - "$1" "$2" <<'PY'
import re, sys, textwrap
text = open(sys.argv[1], encoding="utf-8").read()
match = re.search(rf"- name: {sys.argv[2]}\n.*?\n( +)- \|\n((?:\1 [^\n]*\n|\n)+)", text, re.S)
if not match:
    sys.exit(f"{sys.argv[1]}: no script in container {sys.argv[2]}")
print(textwrap.dedent(match[2]))
PY
}

# prints the command block of a runbook section, without its choice of cluster
runbook_block() { # section
  python3 - "$runbook" "$1" <<'PY'
import re, sys, textwrap
text = open(sys.argv[1], encoding="utf-8").read()
match = re.search(rf"^### {sys.argv[2]}\n(?:(?!#)[^\n]*\n)*?```bash\n((?:[^\n]*\n)*?)```", text, re.M)
if not match:
    sys.exit(f"{sys.argv[1]}: no commands in section {sys.argv[2]}")
print(re.sub(r"^\s*export KUBECONFIG=.*\n", "", textwrap.dedent(match[1]), flags=re.M))
PY
}

primary_exec() {
  local pod
  pod=$(kubectl -n postgres get pod -l cnpg.io/cluster=keycloak-db,cnpg.io/instanceRole=primary -o name)
  kubectl -n postgres exec "$pod" -c postgres -- "$@"
}

mongo_eval() { # javascript
  # shellcheck disable=SC2016
  kubectl -n librechat exec librechat-mongodb-0 -c mongodb -- mongosh --quiet --eval \
    'db.getSiblingDB("admin").auth(process.env.MONGO_INITDB_ROOT_USERNAME, process.env.MONGO_INITDB_ROOT_PASSWORD);'"$1"
}

# the restore overwrites data, so the databases of the second cluster must be empty
require_empty() {
  local count
  count=$(primary_exec psql -d keycloak -Atc "select count(*) from pg_tables where schemaname = 'public'")
  [[ $count == 0 ]] || fail "the PostgreSQL database of the second cluster is not empty"
  count=$(mongo_eval 'print(db.getSiblingDB("LibreChat").getCollectionNames().length)')
  [[ $count == 0 ]] || fail "the MongoDB database of the second cluster is not empty"
}

# the newest copy of the kind, checked against its checksum (runbook, step 3)
newest_copy() { # directory suffix
  local file
  file=$(find "$1" -type f -name "*.$2" | awk -F/ '{print $NF "\t" $0}' | sort | tail -n 1 | cut -f2)
  [[ -n $file ]] || fail "no *.$2 copy in $1"
  (cd "$(dirname "$file")" && sha256sum --check --quiet --strict "$(basename "$file").sha256" >&2) ||
    fail "checksum of $file does not match"
  printf '%s\n' "$file"
}

restore() { # directory kind suffix section
  local copy block
  copy=$(newest_copy "$1/$2" "$3")
  block=$(runbook_block "$4")
  [[ $block == *"path/to/copy.$3"* ]] || fail "section '$4' does not take path/to/copy.$3"
  # the path goes into shell commands, so it is quoted for the shell
  printf -v copy '%q' "$copy"
  block=${block//path\/to\/copy.$3/"$copy"}
  bash -c "set -euo pipefail
$block" || fail "$2: the restore commands of the runbook failed"
}

control_of() { # kind
  local jwt token
  case $1 in
    postgres) primary_exec psql -d keycloak -Atc 'select value from restore_control' ;;
    mongodb) mongo_eval 'print(db.getSiblingDB("LibreChat").restore_control.findOne().value)' ;;
    openbao)
      jwt=$(kubectl -n postgres create token external-secrets-openbao --audience openbao --duration 10m)
      token=$(printf '%s' "$jwt" | kubectl -n openbao exec -i openbao-0 -- \
        bao write -field=token auth/kubernetes/login role=external-secrets-postgres jwt=-)
      printf '%s\n' "$token" | kubectl -n openbao exec -i openbao-0 -- sh -c \
        'read -r BAO_TOKEN; export BAO_TOKEN; bao kv get -mount=secret -field=marker postgres/restore-control'
      ;;
  esac
}

restore_and_verify() { # directory-with-<kind>/-subdirectories expected-control-value
  local entry kind suffix section value
  require_empty
  for entry in "${kinds[@]}"; do
    IFS=: read -r kind suffix section <<<"$entry"
    restore "$1" "$kind" "$suffix" "$section"
    if [[ $kind == openbao ]]; then
      # the deleted pod may not be created again yet, and a wait for its readiness would fail at once
      kubectl -n openbao wait --for=create pod/openbao-0 --timeout=300s >/dev/null ||
        fail "openbao-0 is not created again after the restore"
      kubectl -n openbao wait --for=condition=Ready pod/openbao-0 --timeout=300s >/dev/null ||
        fail "openbao-0 is not Ready after the restore"
    fi
    value=$(control_of "$kind") || fail "$kind: the control record cannot be read"
    [[ $value == "$2" ]] || fail "$kind: the control record differs after the restore"
    echo "ok: $kind restored, control record matches"
  done
}

offline() (
  # a directory with client tools only must not hide a server installed elsewhere
  pg=$(find /usr/lib/postgresql/*/bin/initdb 2>/dev/null | sort -V | tail -n 1 || true)
  pg=${pg%/initdb}
  [[ -n $pg ]] || pg=$(dirname "$(command -v initdb || echo /missing/initdb)")
  [[ -x $pg/initdb ]] || fail "PostgreSQL server binaries (initdb) are not installed"

  # a short path for the sockets; as root the servers run as the user postgres, who must reach it
  work=$(mktemp -d /tmp/restore-test.XXXXXX)
  chmod 755 "$work"
  as_server=()
  ((EUID != 0)) || as_server=(runuser -u postgres --)
  # shellcheck disable=SC2329
  cleanup() {
    local name
    for name in first second; do
      [[ ! -f $work/$name/data/postmaster.pid ]] ||
        "${as_server[@]}" "$pg/pg_ctl" -D "$work/$name/data" -m immediate stop >/dev/null
    done
    rm -rf "${work:?}"
  }
  trap cleanup EXIT
  cd_root=$PWD

  server() { # name
    mkdir "$work/$1"
    ((EUID != 0)) || chown postgres "$work/$1"
    (cd "$work" && "${as_server[@]}" "$pg/initdb" -D "$work/$1/data" -U postgres -A trust --encoding=UTF8 --locale=C >/dev/null &&
      "${as_server[@]}" "$pg/pg_ctl" -D "$work/$1/data" -l "$work/$1/log" -w \
        -o "-c listen_addresses='' -k $work/$1" start >/dev/null) || fail "PostgreSQL did not start"
    "$pg/psql" -qX -h "$work/$1" -U postgres -v ON_ERROR_STOP=1 \
      -c 'create role keycloak login' -c 'create database keycloak owner keycloak'
  }
  server first
  server second
  control="control-record контроль $RANDOM"
  "$pg/psql" -qX -h "$work/first" -U keycloak -d keycloak -v ON_ERROR_STOP=1 \
    -c 'create table restore_control(value text)' -c "insert into restore_control values ('$control')"

  mkdir -p "$work/bin" "$work/s3" "$work/source" "$work/target" "$work/corrupt"
  printf '%s\n' "$control" >"$work/source/openbao"
  printf '%s\n' "$control" >"$work/source/mongodb"

  # kubectl of the second cluster: exec runs the command here, against the target data
  cat >"$work/bin/kubectl" <<'STUB'
#!/usr/bin/env bash
set -euo pipefail
case " $* " in
  *" create token "*) echo stub-jwt ;;
  *" get pod "*) echo pod/keycloak-db-1 ;;
  # like a StatefulSet, the deleted pod does not exist until it is waited for by creation
  *" delete pod openbao-0 "*) touch "$STUB_TARGET/openbao-gone" ;;
  *" wait --for=create pod/openbao-0 "*) rm -f "$STUB_TARGET/openbao-gone" ;;
  *" wait "*) [[ ! -f $STUB_TARGET/openbao-gone ]] || { echo "Error from server (NotFound): openbao-0" >&2; exit 1; } ;;
  *" exec "*)
    while [[ $1 != -- ]]; do shift; done
    shift
    exec "$@"
    ;;
  *) echo "unexpected kubectl $*" >&2; exit 1 ;;
esac
STUB
  cat >"$work/bin/bao" <<'STUB'
#!/usr/bin/env bash
set -euo pipefail
case "$*" in
  "write -field=token "*) echo stub-token ;;
  "operator raft snapshot save "*) cp "$STUB_SOURCE/openbao" "${@: -1}" ;;
  "operator raft snapshot restore -force /dev/stdin") cat >"$STUB_TARGET/openbao" ;;
  "policy write "* | "write auth/"*) cat >/dev/null ;;
  "kv get "*) cat "$STUB_TARGET/openbao" ;;
  *) echo "unexpected bao $*" >&2; exit 1 ;;
esac
STUB
  cat >"$work/bin/mongodump" <<'STUB'
#!/usr/bin/env bash
set -euo pipefail
for argument; do
  [[ $argument != --archive=* ]] || gzip -c "$STUB_SOURCE/mongodb" >"${argument#--archive=}"
done
STUB
  cat >"$work/bin/mongorestore" <<'STUB'
#!/usr/bin/env bash
set -euo pipefail
gzip -dc >"$STUB_TARGET/mongodb"
STUB
  cat >"$work/bin/mongosh" <<'STUB'
#!/usr/bin/env bash
set -euo pipefail
case "${@: -1}" in
  *getCollectionNames*) if [[ -f $STUB_TARGET/mongodb ]]; then echo 1; else echo 0; fi ;;
  *restore_control*) cat "$STUB_TARGET/mongodb" ;;
  *) echo "unexpected mongosh" >&2; exit 1 ;;
esac
STUB
  cat >"$work/bin/rclone" <<'STUB'
#!/usr/bin/env bash
set -euo pipefail
[[ $1 == copy ]] || { echo "unexpected rclone $1" >&2; exit 1; }
mkdir -p "$STUB_S3/${3#:s3:}"
cp "$2"/* "$STUB_S3/${3#:s3:}/"
STUB
  chmod +x "$work/bin/"*
  export PATH="$work/bin:$pg:$PATH" STUB_S3=$work/s3 STUB_SOURCE=$work/source STUB_TARGET=$work/target

  # the copies are made by the scripts of the backup jobs, with /work replaced by a directory
  backup() { # kind template dump-container prefix
    local dir=$work/job-$1 dump upload
    mkdir "$dir"
    dump=$(job_script "$cd_root/$2" "$3")
    upload=$(job_script "$cd_root/$2" upload)
    dump=${dump//\/tmp\/dump.yaml/$work/dump.yaml}
    PGHOST=$work/first PGUSER=postgres PGDATABASE=keycloak PGSSLMODE=disable ROLE=openbao-backup \
      MONGO_URI=mongodb://example.invalid sh -c "${dump//\/work/$dir}" >/dev/null || fail "$1: the dump script failed"
    BUCKET=backups PREFIX=$4 sh -c "${upload//\/work/$dir}" || fail "$1: the upload script failed"
  }
  backup postgres platform/data/postgres/backup.yaml dump 6h/postgres/keycloak-db
  backup openbao "$jobs/cronjob.yaml" snapshot openbao
  backup mongodb "$jobs/mongodb.yaml" dump 6h/mongodb

  # one directory per kind, as downloaded from the bucket; the operator's path may hold spaces
  local copies="$work/downloaded copies"
  mkdir -p "$copies/postgres" "$copies/openbao" "$copies/mongodb"
  cp "$work/s3/backups/6h/postgres/keycloak-db/"* "$copies/postgres/"
  cp "$work/s3/backups/openbao/"* "$copies/openbao/"
  cp "$work/s3/backups/6h/mongodb/"* "$copies/mongodb/"

  export PGHOST=$work/second PGUSER=postgres
  export MONGO_INITDB_ROOT_USERNAME=root MONGO_INITDB_ROOT_PASSWORD=stub

  # a damaged copy must be rejected before it reaches a database
  cp "$copies/postgres/"* "$work/corrupt/"
  printf 'x' >>"$(find "$work/corrupt" -name '*.dump')"
  if (newest_copy "$work/corrupt" dump) >/dev/null 2>&1; then fail "a damaged copy passes the checksum"; fi

  restore_and_verify "$copies" "$control"
  if (require_empty) >/dev/null 2>&1; then fail "a restore over existing data is allowed"; fi
)

offline
echo "PASS: offline restore of each kind (OpenBao and MongoDB servers are stubs)"

if [[ ${AIP_LIVE:-} != 1 ]]; then
  echo "NOT CHECKED: restore into a second cluster needs AIP_LIVE=1"
  exit 0
fi

# KUBECONFIG: a temporary second cluster with the databases installed and empty, their services stopped.
# AIP_COPIES: directory with postgres/, openbao/ and mongodb/, each with a downloaded copy and its .sha256.
# AIP_CONTROL: the value written before the copies to restore_control(value) in keycloak, to the field
# value of LibreChat.restore_control and to the field marker of secret/postgres/restore-control.
[[ -n ${KUBECONFIG:-} ]] || fail "set KUBECONFIG of the temporary second cluster"
[[ $(kubectl config current-context) == *@ai-platform-restore* ]] ||
  fail "KUBECONFIG does not point to an ai-platform-restore cluster"
[[ -d ${AIP_COPIES:-} ]] || fail "set AIP_COPIES to the directory with the downloaded copies"
[[ -n ${AIP_CONTROL:-} ]] || fail "set AIP_CONTROL to the value of the control records"
restore_and_verify "$(cd "$AIP_COPIES" && pwd)" "$AIP_CONTROL"
echo "PASS: one copy of each kind restored into the second cluster"
