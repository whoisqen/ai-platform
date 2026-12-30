#!/usr/bin/env bash
# Dumps a throwaway MongoDB with the script of the backup job and restores it into an empty one (007 T006).
# Needs docker, helm and a Python with PyYAML in $PYTHON.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/../.."

fail() {
  echo "FAIL: $*" >&2
  exit 1
}

# Prints one field of the dump container of the six-hour job.
job_field() {
  helm template backup platform/data/backup --set mongodb.enabled=true |
    "${PYTHON:-python3}" -c '
import sys, yaml
for doc in yaml.safe_load_all(sys.stdin):
    if doc and doc["kind"] == "CronJob" and doc["metadata"]["name"] == "mongodb-backup":
        container = doc["spec"]["jobTemplate"]["spec"]["template"]["spec"]["initContainers"][0]
        print(container["image"] if sys.argv[1] == "image" else container["command"][2])
' "$1"
}

image="$(job_field image)"
script="$(job_field script)"
[[ -n "$image" && -n "$script" ]] || fail "the backup job has no dump container"

# A password with characters that need escaping in neither YAML nor the address; it lives only here.
password="test-$RANDOM$RANDOM"
uri="mongodb://root:$password@127.0.0.1:27017/LibreChat?authSource=admin"
started=()
stop() {
  for id in "${started[@]}"; do docker stop "$id" >/dev/null; done
}
trap stop EXIT

# The user, the read-only root and the dropped capabilities of the pod; --rm discards everything on stop.
start() {
  docker run -d --rm --read-only --cap-drop ALL --user 999:999 -e HOME=/tmp \
    -e MONGO_INITDB_ROOT_USERNAME=root -e MONGO_INITDB_ROOT_PASSWORD="$password" \
    --tmpfs /tmp --tmpfs /work:uid=999 --tmpfs /data/db:uid=999 --tmpfs /data/configdb:uid=999 \
    "$image" mongod --bind_ip_all
}

query() {
  docker exec "$1" mongosh --quiet "$uri" --eval "$2"
}

wait_for() {
  local n=0
  until [[ "$(docker logs "$1" 2>&1)" == *"MongoDB init process complete"* ]] && query "$1" 'db.runCommand("ping")' >/dev/null 2>&1; do
    n=$((n + 1))
    ((n < 60)) || fail "MongoDB did not start"
    sleep 2
  done
}

source_id="$(start)"
started+=("$source_id")
target_id="$(start)"
started+=("$target_id")
wait_for "$source_id"
wait_for "$target_id"

query "$source_id" 'db.conversations.insertOne({marker: "control-record"})' >/dev/null
docker exec -e MONGO_URI="$uri" "$source_id" sh -c "$script" >/dev/null 2>&1 || fail "the dump script failed"
docker exec "$source_id" sh -c 'cd /work && sha256sum --check --quiet ./*.sha256' || fail "the checksum does not match"

# The restore runs the script of the runbook, so the documented command is what is tested.
restore="$("${PYTHON:-python3}" -c '
import re, sys
text = open("docs/runbooks/disaster-recovery.md", encoding="utf-8").read()
print(re.search(r"-c mongodb -- sh -c \x27(.*?)\x27 <", text, re.S).group(1))
')"
[[ -n "$restore" ]] || fail "the runbook has no restore script"

docker exec "$source_id" sh -c 'cat /work/*.archive.gz' |
  docker exec -i "$target_id" sh -c "$restore" >/dev/null 2>&1 || fail "the restore script of the runbook failed"

if docker exec "$target_id" grep -rqsF "$password" /tmp; then fail "the restore left the password in /tmp"; fi

[[ "$(query "$target_id" 'db.conversations.countDocuments({marker: "control-record"})')" == 1 ]] ||
  fail "the restored database has no control record"

echo "PASS: MongoDB dump and restore"
