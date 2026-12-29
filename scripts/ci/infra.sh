#!/usr/bin/env bash
# Plan, apply and drift check of one OpenTofu state; the job log is public, so tool output is never printed.
set -euo pipefail

die() {
  echo "infra: $*" >&2
  exit 1
}

need() {
  local name
  for name in "$@"; do
    [[ -n "${!name:-}" ]] || die "$name is not set"
  done
}

[[ $# -eq 2 && "$1" =~ ^(plan|apply|drift)$ && "$2" =~ ^(cluster|services)$ ]] ||
  die "usage: $0 plan|apply|drift cluster|services"
command="$1"
stack="$2"

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
dir="${STACKS_DIR:-$root/infra/envs/prod}/$stack"
need CONFIG_DIR TF_ENCRYPTION

# GitHub passes a missing secret as an empty string, which OpenTofu cannot parse.
for name in TF_VAR_system_user_data TF_VAR_vpn_user_data TF_VAR_state_replication_secrets; do
  [[ -n "${!name:-}" ]] || unset "$name"
done
unset TF_LOG TF_CLI_ARGS

umask 077
work="$(mktemp -d "${RUNNER_TEMP:-${TMPDIR:-/tmp}}/infra.XXXXXX")"
trap 'rm -rf "$work"' EXIT
export TF_DATA_DIR="$work/data"
log="$work/log"
planfile="$work/$stack.tfplan"
var_file="$CONFIG_DIR/$stack.tfvars"

private() { "$@" >>"$log" 2>&1; }

failed() { die "$1 failed (exit $2); details are not printed in the public log"; }

init() {
  local status=0
  private tofu -chdir="$dir" init -input=false -lockfile=readonly -no-color \
    -backend-config="$CONFIG_DIR/$stack.tfbackend" || status=$?
  ((status == 0)) || failed "tofu init" "$status"
}

# Sets changes to yes or no; any other result of the plan stops the script.
make_plan() {
  local status=0
  private tofu -chdir="$dir" plan -input=false -no-color -lock-timeout=10m -detailed-exitcode \
    -var-file="$var_file" -out="$planfile" || status=$?
  case "$status" in
    0) changes=no ;;
    2) changes=yes ;;
    *) failed "tofu plan" "$status" ;;
  esac
}

s3() {
  local status=0
  private aws --endpoint-url "$PLAN_S3_ENDPOINT" s3 "$@" --only-show-errors || status=$?
  ((status == 0)) || failed "S3 $1" "$status"
}

sha256() { sha256sum "$1" | cut -d' ' -f1; }

# The plan JSON holds values and the check prints addresses, so both stay out of the public log.
check_plan() {
  local status=0
  tofu -chdir="$dir" show -json "$planfile" >"$work/plan.json" 2>>"$log" || failed "tofu show" "$?"
  private python3 -B "$root/scripts/checks/infra_policy.py" --plan "$work/plan.json" || status=$?
  ((status == 0)) ||
    die "the policy check rejected the plan or did not run; details are not printed in the public log"
}

cmd_plan() {
  need PLAN_BUCKET PLAN_S3_ENDPOINT PLAN_ID
  [[ "$PLAN_ID" =~ ^[0-9]+-[0-9]+$ ]] || die "PLAN_ID must be <run id>-<attempt>"
  local key="plans/$stack/$PLAN_ID.tfplan"
  init
  make_plan
  # An unencrypted OpenTofu plan is a zip archive; it must not leave the runner.
  [[ "$(head -c 2 "$planfile")" != PK ]] || die "the plan is not encrypted, check TF_ENCRYPTION"
  check_plan
  s3 cp "$planfile" "s3://$PLAN_BUCKET/$key"
  local hash
  hash="$(sha256 "$planfile")"
  if [[ -n "${GITHUB_OUTPUT:-}" ]]; then
    printf 'plan_key=%s\nplan_sha256=%s\n' "$key" "$hash" >>"$GITHUB_OUTPUT"
  fi
  echo "changes: $changes"
  echo "plan: $key (encrypted, in the plan bucket)"
  echo "sha256: $hash"
}

# GitHub creates a missing environment without protection, so the approval itself is checked.
require_approval() {
  local response="$work/approvals"
  gh api "repos/$GITHUB_REPOSITORY/actions/runs/$GITHUB_RUN_ID/approvals" >"$response" 2>>"$log" ||
    die "not approved: the approval history of this run cannot be read"
  jq -e 'type == "array" and any(.[]; .state == "approved" and any(.environments[]; .name == "prod"))' \
    "$response" >/dev/null 2>>"$log" ||
    die "not approved: no approval for the prod environment in this run"
}

# OpenTofu leaves errored.tfstate on the runner when the backend rejects the new state.
save_errored_state() {
  local errored="$1" key attempt
  key="errored/$stack/$GITHUB_RUN_ID-${GITHUB_RUN_ATTEMPT:-1}.tfstate"
  # The plan still matches the old state, so a second apply would create the resources twice.
  private aws --endpoint-url "$PLAN_S3_ENDPOINT" s3 rm "s3://$PLAN_BUCKET/$PLAN_KEY" --only-show-errors ||
    echo "infra: the used plan could not be removed, do not apply it again" >&2
  jq -e 'has("encrypted_data")' "$errored" >/dev/null 2>>"$log" ||
    die "STATE NOT SAVED: the leftover state is not encrypted and is lost with this runner; check the cloud resources before any apply"
  for attempt in 1 2 3 4 5; do
    if private aws --endpoint-url "$PLAN_S3_ENDPOINT" s3 cp "$errored" "s3://$PLAN_BUCKET/$key" --only-show-errors; then
      die "recovery needed: the state was not written; its encrypted copy is $key in the plan bucket (docs/runbooks/infra-apply.md)"
    fi
    ((attempt == 5)) || sleep $((attempt * ${STATE_SAVE_DELAY:-10}))
  done
  die "STATE NOT SAVED: the upload failed and the state is lost with this runner; check the cloud resources before any apply"
}

cmd_apply() {
  need PLAN_BUCKET PLAN_S3_ENDPOINT PLAN_KEY PLAN_SHA256 GITHUB_REPOSITORY GITHUB_RUN_ID
  [[ "$PLAN_KEY" =~ ^plans/$stack/[0-9]+-[0-9]+\.tfplan$ ]] || die "PLAN_KEY is not a plan of the $stack state"
  require_approval
  s3 cp "s3://$PLAN_BUCKET/$PLAN_KEY" "$planfile"
  [[ "$(sha256 "$planfile")" == "$PLAN_SHA256" ]] || die "the stored plan differs from the reviewed one"
  [[ ! -e "$dir/errored.tfstate" ]] || die "errored.tfstate already exists in the stack directory, recover it first"
  init
  local status=0
  private tofu -chdir="$dir" apply -input=false -no-color -lock-timeout=10m "$planfile" || status=$?
  [[ ! -f "$dir/errored.tfstate" ]] || save_errored_state "$dir/errored.tfstate"
  ((status == 0)) || failed "tofu apply" "$status"
  echo "apply: done"
  private aws --endpoint-url "$PLAN_S3_ENDPOINT" s3 rm "s3://$PLAN_BUCKET/$PLAN_KEY" --only-show-errors ||
    die "the plan was applied, but it could not be removed from the plan bucket"
}

# Only resource addresses and actions go into the issue, never values.
report_drift() {
  need CONFIG_REPO ISSUE_TOKEN
  local title="Infrastructure drift: prod/$stack" body="$work/body" number
  tofu -chdir="$dir" show -json "$planfile" >"$work/plan.json" 2>>"$log" || failed "tofu show" "$?"
  {
    echo "The daily plan of the \`$stack\` state differs from the code."
    echo "Run: ${RUN_URL:-unknown}"
    echo
    jq -r '.resource_changes // [] | .[] | select(.change.actions != ["no-op"] and .change.actions != ["read"])
      | "- `\(.address)`: \(.change.actions | join(", "))"' "$work/plan.json"
  } >"$work/full" 2>>"$log" || failed "reading the plan" "$?"
  # GitHub rejects bodies over 65536 characters.
  head -c 60000 "$work/full" >"$body"

  GH_TOKEN="$ISSUE_TOKEN" gh issue list --repo "$CONFIG_REPO" --state open --limit 200 \
    --json number,title >"$work/issues" 2>>"$log" || failed "listing issues" "$?"
  number="$(jq -r --arg title "$title" 'map(select(.title == $title)) | .[0].number // empty' "$work/issues" 2>>"$log")" ||
    failed "reading issues" "$?"
  if [[ -n "$number" ]]; then
    GH_TOKEN="$ISSUE_TOKEN" private gh issue comment "$number" --repo "$CONFIG_REPO" --body-file "$body" ||
      failed "commenting the issue" "$?"
  else
    GH_TOKEN="$ISSUE_TOKEN" private gh issue create --repo "$CONFIG_REPO" --title "$title" --body-file "$body" ||
      failed "creating the issue" "$?"
  fi
}

cmd_drift() {
  init
  make_plan
  if [[ "$changes" == no ]]; then
    echo "drift: none"
    return
  fi
  echo "drift: present"
  report_drift
}

"cmd_$command"
