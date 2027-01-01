#!/usr/bin/env bash
# Deletes the local cluster keeping S3, restores it from Git and the copy, and times every step (009 US2, SC-002).
set -euo pipefail
# an inherited trace would print the unseal key, tokens and passwords
set +x
umask 077

repo=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
die() { echo "full_test.sh: $*" >&2; exit 1; }

profile=${PROFILE:-local}
[[ $profile == local ]] || die "only the local profile can be destroyed, got PROFILE=$profile"
cluster=${AIP_CLUSTER:-ai-platform-local}
[[ $cluster =~ ^ai-platform[a-z0-9-]*$ ]] || die "cluster name must start with ai-platform: $cluster"
[[ $cluster != ai-platform-ci ]] || die "$cluster is not a local cluster"
# The state directory is removed with the cluster, so it must not be able to hold the keys.
dir=$repo/.local/$cluster
[[ ${AIP_DIR:-$dir} == "$dir" ]] || die "AIP_DIR must be unset or $dir"
cache=${AIP_CACHE:-ai-platform}
[[ $cache =~ ^ai-platform[a-z0-9-]*$ ]] || die "AIP_CACHE must start with ai-platform: $cache"
[[ ${AIP_DISASTER_CONFIRM:-} == "$cluster" ]] ||
  die "this deletes cluster $cluster and its volumes; to confirm set AIP_DISASTER_CONFIRM=$cluster"

timeout=${AIP_DR_TIMEOUT:-900}
[[ $timeout =~ ^[0-9]+$ ]] || die "AIP_DR_TIMEOUT must be a number of seconds"
apps=$repo/clusters/local/apps
unseal_key=${AIP_KEYS_DIR:-$repo/.local/openbao}/unseal.key
s3_keys=$repo/.local/cache/$cache/s3/keys.env

run=$(date -u +%Y%m%d%H%M%S)-$$
mkdir -p "$repo/.local/disaster"
report=$repo/.local/disaster/report-$run.txt
work=$(mktemp -d "$repo/.local/disaster/work-XXXXXX")

k() { kubectl --kubeconfig "$dir/kubeconfig" "$@"; }
local_script() { # name arguments...
  local name=$1
  shift
  PROFILE=local AIP_CLUSTER=$cluster AIP_DIR=$dir AIP_CACHE=$cache AIP_ROOT=1 "$repo/scripts/local/$name" "$@"
}

current='' step_start=0 total_start=$SECONDS deleted=0 restore_access=0 key=''
record() { echo "$*" | tee -a "$report"; }
step_done() { # ok|FAILED
  [[ -z $current ]] || record "$current $1 $((SECONDS - step_start))s"
  current=''
}
step() {
  step_done ok
  current=$1 step_start=$SECONDS
  echo "==> $1"
}

# The token lives 10 minutes and travels only through stdin.
login() { # service-account role
  k -n openbao create token "$1" --audience openbao --duration 10m |
    k -n openbao exec -i openbao-0 -- bao write -field=token auth/kubernetes/login "role=$2" jwt=-
}

remove_restore_access() {
  local admin
  admin=$(login openbao-admin openbao-admin) || return 1
  # shellcheck disable=SC2016
  printf '%s\n' "$admin" | k -n openbao exec -i openbao-0 -- sh -c '
    read -r BAO_TOKEN; export BAO_TOKEN; status=0
    bao delete auth/kubernetes/role/openbao-restore || status=1
    bao policy delete openbao-restore || status=1
    exit $status' >/dev/null
}

finish() {
  local status=$? result=ok
  trap - EXIT
  set +e
  ((status == 0)) || result=FAILED
  step_done "$result"
  if ((restore_access)) && ! remove_restore_access; then
    echo "full_test.sh: the temporary role openbao-restore may remain, see docs/runbooks/disaster-recovery.md" >&2
  fi
  record "total $result $((SECONDS - total_start))s"
  rm -rf "${work:?}"
  if ((status != 0 && deleted)); then
    echo "full_test.sh: the cluster was deleted and is not restored; the copy is s3://backups/$key," \
      "restore it by docs/runbooks/disaster-recovery.md" >&2
  fi
  echo "report: $report"
  exit "$status"
}
trap finish EXIT
trap 'exit 130' INT TERM

# Everything the restore needs from the repository and the host; all gaps are reported at once.
check_repository() {
  local missing=() app
  [[ -f $apps/openbao.yaml ]] || missing+=("no OpenBao application: clusters/local/apps/openbao.yaml")
  [[ -f $apps/backup.yaml ]] ||
    missing+=("no backup application: clusters/local/apps/backup.yaml (platform/data/backup); it also needs Secret backup/backup-s3 and s3.cidrs and s3.port in values-local.yaml")
  for app in keycloak librechat; do
    [[ ! -f $apps/$app.yaml ]] ||
      missing+=("$app is installed by clusters/local, but this test does not restore its database yet")
  done
  # up.sh takes keys only from .local, and down.sh removes the state directory
  local place real state
  state=$(realpath -m -- "$dir")
  for place in "$(dirname "$unseal_key")" "$unseal_key"; do
    real=$(realpath -m -- "$place")
    # the path as written must not pass through the state directory either
    [[ $real == */.local/* && $real/ != "$state"/* && $(realpath -ms -- "$place")/ != "$dir"/* ]] && continue
    missing+=("the OpenBao unseal key must stay in a .local directory outside $dir: $place")
    break
  done
  # the same size test as keys.sh, which rejects a symlinked key during the recreation
  [[ -f $unseal_key && $(stat -c %s "$unseal_key") -eq 32 ]] ||
    missing+=("no 32-byte OpenBao unseal key at $unseal_key: a snapshot is useless without it")
  [[ -f $s3_keys ]] || missing+=("no S3 keys at $s3_keys")
  ((${#missing[@]} == 0)) && return
  printf 'full_test.sh: missing: %s\n' "${missing[@]}" >&2
  die "preflight failed, nothing was deleted"
}

# Verify 1 and 2 of the runbook, run before the loss and after the restore.
check_services() {
  local external
  k wait --for=condition=Ready nodes --all --timeout="${timeout}s" >/dev/null || die "not all nodes are Ready"
  k -n argocd wait applications --all --for=jsonpath='{.status.sync.status}'=Synced --timeout="${timeout}s" >/dev/null ||
    die "not every Argo CD application is Synced"
  k -n argocd wait applications --all --for=jsonpath='{.status.health.status}'=Healthy --timeout="${timeout}s" >/dev/null ||
    die "not every Argo CD application is Healthy"
  k -n openbao exec openbao-0 -- bao status >/dev/null || die "OpenBao is sealed or does not answer"
  external=$(k get externalsecrets.external-secrets.io -A -o name) || die "cannot list ExternalSecrets"
  [[ -z $external ]] ||
    k wait externalsecrets.external-secrets.io --all -A --for=condition=Ready --timeout="${timeout}s" >/dev/null ||
    die "not every ExternalSecret is Ready"
}

preflight() {
  local tool found stored
  check_repository
  # everything up.sh needs, checked while the cluster still exists
  for tool in docker talosctl kubectl helm curl sha256sum openssl git; do
    command -v "$tool" >/dev/null || die "$tool is not installed (run through mise exec)"
  done
  docker info >/dev/null 2>&1 || die "Docker is not running"
  found=$(git -C "$repo" status --porcelain) || die "cannot read the Git state"
  [[ -z $found ]] || die "uncommitted changes: the cluster is rebuilt from the last commit"
  [[ -s $dir/kubeconfig ]] || die "no $dir/kubeconfig, run make local first"
  [[ $(k config current-context) == *@"$cluster" ]] || die "the kubeconfig context is not of cluster $cluster"
  # the snapshot opens only with the key of this cluster, so the file must hold the same one
  stored=$(k -n openbao get secret openbao-unseal --ignore-not-found -o 'jsonpath={.data.unseal\.key}') ||
    die "cannot read the cluster"
  [[ -n $stored && $stored == "$(base64 -w0 "$unseal_key")" ]] ||
    die "$unseal_key differs from Secret openbao/openbao-unseal, the copy could not be opened after the deletion"
  found=$(k -n backup get cronjob openbao-backup --ignore-not-found -o name) || die "cannot read the cluster"
  [[ -n $found ]] || die "CronJob backup/openbao-backup is not installed"
  found=$(k -n backup get secret backup-s3 --ignore-not-found -o name) || die "cannot read the cluster"
  [[ -n $found ]] || die "Secret backup/backup-s3 is missing, the backup job cannot upload"
  found=$(k get clusters.postgresql.cnpg.io -A -o name) || die "cannot list PostgreSQL clusters"
  [[ -z $found ]] || die "PostgreSQL clusters exist and this test does not restore them: $found"
  found=$(k -n librechat get statefulset librechat-mongodb --ignore-not-found -o name) || die "cannot read the cluster"
  [[ -z $found ]] || die "MongoDB runs and this test does not restore it"
  check_services
}

# Only digests stay in memory, values are never printed or written to disk.
declare -A digests=()
record_paths() {
  local name
  echo local/dr-control
  echo local/keycloak-db
  echo local/keycloak-admin
  sed -n 's/^  - username: //p' "$repo/clusters/local/users.yaml" | while read -r name; do echo "local/user-$name"; done
}

secret_digest() { # token path
  local value
  # shellcheck disable=SC2016
  value=$(printf '%s\n' "$1" |
    k -n openbao exec -i openbao-0 -- sh -c 'read -r BAO_TOKEN; export BAO_TOKEN; bao kv get -mount=secret -field=password "$1"' sh "$2") ||
    die "cannot read secret/$2 from OpenBao"
  [[ -n $value ]] || die "secret/$2 is empty"
  printf %s "$value" | sha256sum | cut -d' ' -f1
}

write_records() {
  local token path
  token=$(login openbao-local local-accounts) || die "cannot log in to OpenBao as local-accounts"
  # shellcheck disable=SC2016
  { printf '%s\n' "$token"; openssl rand -hex 16 | tr -d '\n'; } |
    k -n openbao exec -i openbao-0 -- sh -c 'read -r BAO_TOKEN; export BAO_TOKEN; bao kv put -mount=secret "$1" password=-' sh local/dr-control >/dev/null ||
    die "cannot write the control record"
  for path in $(record_paths); do
    digests[$path]=$(secret_digest "$token" "$path")
  done
}

job=dr-openbao-${run%-*}
take_copy() {
  k -n backup create job --from=cronjob/openbao-backup "$job" >/dev/null || die "cannot start the backup job $job"
  k -n backup wait --for=condition=complete "job/$job" --timeout="${timeout}s" >/dev/null ||
    die "the backup job $job did not complete, see kubectl -n backup logs job/$job --all-containers"
}

# signed request with the read key; the key goes through stdin, not the process arguments
s3() { # path curl-arguments...
  local path=$1 endpoint
  shift
  endpoint=$(local_script s3.sh endpoint) || die "S3 is not running"
  (
    # shellcheck source=/dev/null
    source "$s3_keys"
    printf 'user = "%s:%s"\n' "$READER_KEY" "$READER_SECRET" |
      curl -fsS -K - --aws-sigv4 aws:amz:us-east-1:s3 "$@" "http://$endpoint/$path"
  )
}

# downloads the copy and its .sha256 file, compares them and prints the digest
fetch_copy() {
  local file=$work/${key##*/} expected actual
  s3 "backups/$key" -o "$file" || die "cannot download $key from S3"
  s3 "backups/$key.sha256" -o "$file.sha256" || die "cannot download $key.sha256 from S3"
  expected=$(awk 'NR == 1 {print $1}' "$file.sha256")
  actual=$(sha256sum "$file" | cut -d' ' -f1)
  [[ -s $file && $expected == "$actual" ]] || die "checksum of $key does not match its .sha256 file"
  echo "$actual"
}

copy_digest=''
verify_copy() {
  local listing
  listing=$(s3 "backups?list-type=2&prefix=openbao%2F") || die "cannot list the backup bucket"
  key=$(grep -o '<Key>[^<]*</Key>' <<<"$listing" | sed 's/<[^>]*>//g' |
    grep -E "^openbao/[0-9TZ]+-$job-[a-z0-9]+\.snap\$" | head -n 1) || die "no copy in S3 from the job $job"
  copy_digest=$(fetch_copy)
  echo "copy $key, sha256 $copy_digest"
}

wait_openbao() {
  local deadline=$((SECONDS + timeout))
  until [[ $(k -n openbao get pod openbao-0 -o 'jsonpath={.status.conditions[?(@.type=="Ready")].status}' 2>/dev/null) == True ]] &&
    k -n openbao exec openbao-0 -- bao status >/dev/null 2>&1; do
    ((SECONDS < deadline)) || die "OpenBao is not ready and unsealed after $timeout s"
    sleep 5
  done
}

# "Restore the OpenBao snapshot" of the runbook, with the copy downloaded again from S3.
restore_openbao() {
  local admin restore digest
  wait_openbao
  digest=$(fetch_copy)
  [[ $digest == "$copy_digest" ]] || die "checksum of $key changed since before the deletion"
  admin=$(login openbao-admin openbao-admin) || die "cannot log in to OpenBao as openbao-admin"
  restore_access=1
  # shellcheck disable=SC2016
  printf '%s\n' "$admin" | k -n openbao exec -i openbao-0 -- sh -c '
    read -r BAO_TOKEN; export BAO_TOKEN
    printf "path \"sys/storage/raft/snapshot-force\" { capabilities = [\"update\"] }\n" | bao policy write openbao-restore - &&
    bao write auth/kubernetes/role/openbao-restore bound_service_account_names=openbao-admin \
      bound_service_account_namespaces=openbao audience=openbao token_policies=openbao-restore token_ttl=10m token_max_ttl=10m' >/dev/null ||
    die "cannot add the temporary restore role"
  restore=$(login openbao-admin openbao-restore) || die "cannot log in to OpenBao as openbao-restore"
  { printf '%s\n' "$restore"; cat "$work/${key##*/}"; } | k -n openbao exec -i openbao-0 -- \
    sh -c 'read -r BAO_TOKEN; export BAO_TOKEN; bao operator raft snapshot restore -force /dev/stdin' ||
    die "the snapshot restore failed"
  k -n openbao delete pod openbao-0 >/dev/null || die "cannot restart OpenBao"
  wait_openbao
  # a snapshot taken while the temporary role existed brings it back
  remove_restore_access || die "cannot remove the temporary role openbao-restore"
  restore_access=0
}

compare_records() {
  local token path digest
  token=$(login openbao-local local-accounts) || die "cannot log in to OpenBao as local-accounts"
  for path in $(record_paths); do
    digest=$(secret_digest "$token" "$path") || die "secret/$path differs after the restore: it is missing"
    [[ $digest == "${digests[$path]}" ]] || die "secret/$path differs after the restore"
    echo "secret/$path matches"
  done
}

step preflight
preflight
step control-records
write_records
step backup
take_copy
step verify-copy
verify_copy
step delete
deleted=1
local_script down.sh
step recreate
local_script up.sh
step restore
restore_openbao
step compare
compare_records
step services
check_services
step_done ok
echo "PASS: the OpenBao data survived the loss of cluster $cluster"
echo "Not checked: US2.3 (sign-in, chat history, rights), model requests and new copies (runbook Verify 4 to 6)"
