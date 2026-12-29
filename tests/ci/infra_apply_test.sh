#!/usr/bin/env bash
# Runs the plan, apply and drift pipelines on a local encrypted state with stubbed aws and gh; no cloud.
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
script="$root/scripts/ci/infra.sh"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

fail() {
  echo "FAIL: $*" >&2
  [[ ! -f "$tmp/out" ]] || sed 's/^/  | /' "$tmp/out" >&2
  exit 1
}

unset AWS_ACCESS_KEY_ID AWS_SECRET_ACCESS_KEY NEBIUS_IAM_TOKEN GH_TOKEN ISSUE_TOKEN GITHUB_OUTPUT TF_LOG TF_DATA_DIR TF_CLI_ARGS
unset TF_VAR_system_user_data TF_VAR_vpn_user_data TF_VAR_state_replication_secrets

marker=sensitive-marker-value
resource=zz_private_resource
bucket=private-plan-bucket
repo=example-owner/private-config

mkdir -p "$tmp/bin" "$tmp/s3" "$tmp/stacks/cluster" "$tmp/config" "$tmp/runner"

cat >"$tmp/bin/aws" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
echo "aws $*" >>"$FAKE_DIR/calls"
args=()
while (($#)); do
  case "$1" in
    --endpoint-url) shift 2 ;;
    --only-show-errors) shift ;;
    *) args+=("$1"); shift ;;
  esac
done
path() { case "$1" in s3://*) echo "$FAKE_DIR/s3/${1#s3://}" ;; *) echo "$1" ;; esac; }
echo "aws: ${args[*]}"
case "${args[1]}" in
  cp) mkdir -p "$(dirname "$(path "${args[3]}")")"; cp "$(path "${args[2]}")" "$(path "${args[3]}")" ;;
  rm) [[ -z "${FAKE_RM_BROKEN:-}" ]] || exit 1; rm -f "$(path "${args[2]}")" ;;
  *) exit 2 ;;
esac
EOF

cat >"$tmp/bin/gh" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
echo "gh $*" >>"$FAKE_DIR/calls"
case "$1 $2" in
  "api "*) cat "$FAKE_DIR/approvals" ;;
  "issue list") cat "$FAKE_DIR/issues" ;;
  "issue create" | "issue comment")
    [[ "${GH_TOKEN:-}" == issue-token ]] || exit 4
    [[ ! -f "$FAKE_DIR/gh-broken" ]] || exit 1
    while (($#)); do
      if [[ "$1" == --body-file ]]; then cp "$2" "$FAKE_DIR/body"; fi
      shift
    done
    echo "https://github.com/example-owner/private-config/issues/1"
    ;;
  *) exit 2 ;;
esac
EOF
chmod +x "$tmp/bin/aws" "$tmp/bin/gh"

cat >"$tmp/stacks/cluster/main.tf" <<EOF
terraform {
  backend "local" {}
  encryption {
    state {
      enforced = true
    }
    plan {
      enforced = true
    }
  }
}

variable "marker" {
  type = string

  validation {
    condition     = !startswith(var.marker, "broken")
    error_message = "bad value \${var.marker} for $resource"
  }
}

variable "state_replication_secrets" {
  type      = object({ source = string, destination = string })
  default   = null
  sensitive = true
  ephemeral = true
}

resource "terraform_data" "$resource" {
  input = var.marker
}
EOF

echo "path = \"$tmp/state.tfstate\"" >"$tmp/config/cluster.tfbackend"
tfvars() { echo "marker = \"$1\"" >"$tmp/config/cluster.tfvars"; }

export PATH="$tmp/bin:$PATH" FAKE_DIR="$tmp" RUNNER_TEMP="$tmp/runner"
export STACKS_DIR="$tmp/stacks" CONFIG_DIR="$tmp/config"
export PLAN_BUCKET="$bucket" PLAN_S3_ENDPOINT=https://s3.invalid
export GITHUB_REPOSITORY=example-owner/platform GITHUB_RUN_ID=100
export CONFIG_REPO="$repo" ISSUE_TOKEN=issue-token RUN_URL=https://github.com/example-owner/platform/actions/runs/100
encryption='key_provider "pbkdf2" "test" {
  passphrase = "not-a-real-passphrase-for-tests"
}
method "aes_gcm" "test" {
  keys = key_provider.pbkdf2.test
}
state {
  method = method.aes_gcm.test
}
plan {
  method = method.aes_gcm.test
}'
export TF_ENCRYPTION="$encryption"

# the output is what lands in the public log
run() { "$script" "$@" >"$tmp/out" 2>&1; }
quiet() {
  local secret
  for secret in "$marker" "$resource" "$bucket" "$repo" "$tmp/state.tfstate" not-a-real-passphrase; do
    if grep -qF -- "$secret" "$tmp/out"; then fail "public output contains $secret"; fi
  done
  [[ -z "$(ls -A "$tmp/runner")" ]] || fail "work files were left in RUNNER_TEMP"
}
out_value() { sed -n "s/^$1=//p" "$tmp/github_output" | tail -n 1; }
plan() {
  : >"$tmp/github_output"
  PLAN_ID="$1" GITHUB_OUTPUT="$tmp/github_output" run plan cluster || fail "plan $1 failed"
  quiet
  PLAN_KEY="$(out_value plan_key)"
  PLAN_SHA256="$(out_value plan_sha256)"
  export PLAN_KEY PLAN_SHA256
}
approvals() { echo "$1" >"$tmp/approvals"; }
approved='[{"state":"approved","environments":[{"name":"prod"}]}]'

[[ -x "$script" ]] || fail "scripts/ci/infra.sh is missing"

echo "== plan stores an encrypted plan in S3"
tfvars "$marker-1"
export TF_VAR_state_replication_secrets=""
plan 100-1
unset TF_VAR_state_replication_secrets
grep -q '^changes: yes$' "$tmp/out" || fail "plan did not report changes"
[[ "$PLAN_KEY" == plans/cluster/100-1.tfplan ]] || fail "unexpected plan key '$PLAN_KEY'"
stored="$tmp/s3/$bucket/$PLAN_KEY"
[[ -f "$stored" ]] || fail "plan was not uploaded"
[[ "$(head -c 2 "$stored")" != PK ]] || fail "stored plan is not encrypted"
if grep -aqF "$marker" "$stored"; then fail "stored plan contains plain values"; fi
[[ "$PLAN_SHA256" == "$(sha256sum "$stored" | cut -d' ' -f1)" ]] || fail "wrong plan hash"
grep -qF "$PLAN_SHA256" "$tmp/out" || fail "the reviewer cannot see the plan hash"
[[ ! -f "$tmp/state.tfstate" ]] || fail "plan must not apply"
if grep -qF "$bucket" "$tmp/github_output"; then fail "bucket name in job outputs"; fi

echo "== apply without approval stops"
for response in '[]' \
  '[{"state":"rejected","environments":[{"name":"prod"}]}]' \
  '[{"state":"approved","environments":[{"name":"prod-plan"}]}]' \
  '{"message":"Not Found"}'; do
  approvals "$response"
  : >"$tmp/calls"
  if run apply cluster; then fail "applied with approvals $response"; fi
  quiet
  grep -q 'not approved' "$tmp/out" || fail "no reason for refusal with $response"
  if grep -q '^aws ' "$tmp/calls"; then fail "plan was fetched without approval"; fi
  [[ ! -f "$tmp/state.tfstate" ]] || fail "state changed without approval"
done

echo "== apply refuses a plan that differs from the reviewed one"
approvals "$approved"
if PLAN_SHA256="$(printf '0%.0s' {1..64})" run apply cluster; then fail "applied a different plan"; fi
quiet
if PLAN_KEY=plans/services/100-1.tfplan run apply cluster; then fail "applied a plan of another stack"; fi
quiet
[[ ! -f "$tmp/state.tfstate" ]] || fail "state changed"

echo "== apply runs exactly the saved plan"
tfvars "$marker-2"
TF_VAR_state_replication_secrets='{ source = "a", destination = "b" }' run apply cluster || fail "approved apply failed"
quiet
[[ -f "$tmp/state.tfstate" ]] || fail "state was not written"
if grep -aqF "$marker" "$tmp/state.tfstate"; then fail "state is not encrypted"; fi
[[ ! -f "$stored" ]] || fail "applied plan was not removed"

echo "== a failed cleanup does not look like a failed apply"
tfvars "$marker-1"
plan 100-2
FAKE_RM_BROKEN=1 run apply cluster && fail "cleanup failure ignored"
quiet
grep -q '^apply: done$' "$tmp/out" || fail "a finished apply is not reported"
grep -q 'was applied' "$tmp/out" || fail "cleanup failure is not explained"
tfvars "$marker-2"

echo "== drift reports the unapplied difference in the private repository only"
echo '[]' >"$tmp/issues"
: >"$tmp/calls"
run drift cluster || fail "drift with changes failed"
quiet
grep -q '^drift: present$' "$tmp/out" || fail "drift not reported (the saved plan had the old value)"
grep -q "^gh issue create --repo $repo " "$tmp/calls" || fail "no issue created"
grep -qF "terraform_data.$resource" "$tmp/body" || fail "issue has no resource address"
if grep -qF "$marker" "$tmp/body"; then fail "issue contains resource values"; fi

echo "== an open issue is reused"
echo '[{"number":7,"title":"Infrastructure drift: prod/cluster"}]' >"$tmp/issues"
: >"$tmp/calls"
run drift cluster || fail "second drift failed"
quiet
grep -q "^gh issue comment 7 --repo $repo " "$tmp/calls" || fail "no comment on the open issue"
if grep -q '^gh issue create' "$tmp/calls"; then fail "duplicate issue"; fi

echo "== a failed issue fails the run"
touch "$tmp/gh-broken"
if run drift cluster; then fail "lost drift report was ignored"; fi
quiet
rm "$tmp/gh-broken"

echo "== no drift"
tfvars "$marker-1"
: >"$tmp/calls"
run drift cluster || fail "drift without changes failed"
quiet
grep -q '^drift: none$' "$tmp/out" || fail "expected no drift"
if grep -q '^gh ' "$tmp/calls"; then fail "issue without drift"; fi

echo "== errors stay private and are never reported as no drift"
tfvars "broken-$marker"
for command in plan drift; do
  if PLAN_ID=101-1 run "$command" cluster; then fail "$command ignored an error"; fi
  quiet
  if grep -q 'drift: none' "$tmp/out"; then fail "error reported as no drift"; fi
  grep -q 'failed' "$tmp/out" || fail "$command does not name the failed step"
done

echo "== a stale plan is not applied"
tfvars "$marker-3"
plan 102-1
stale_key="$PLAN_KEY" stale_sha="$PLAN_SHA256"
tfvars "$marker-4"
plan 103-1
run apply cluster || fail "apply of the newer plan failed"
if PLAN_KEY="$stale_key" PLAN_SHA256="$stale_sha" run apply cluster; then fail "stale plan applied"; fi
quiet

echo "== missing settings and unencrypted plans are refused"
if TF_ENCRYPTION="" PLAN_ID=104-1 run plan cluster; then fail "planned without TF_ENCRYPTION"; fi
grep -q 'TF_ENCRYPTION is not set' "$tmp/out" || fail "missing TF_ENCRYPTION not named"
if PLAN_BUCKET="" PLAN_ID=104-1 run plan cluster; then fail "planned without a bucket"; fi
if PLAN_ID=104-1 run plan other; then fail "unknown stack accepted"; fi
mkdir -p "$tmp/plain/cluster"
printf 'terraform {\n  backend "local" {}\n}\nvariable "marker" {}\nresource "terraform_data" "x" {\n  input = var.marker\n}\n' >"$tmp/plain/cluster/main.tf"
echo "path = \"$tmp/plain.tfstate\"" >"$tmp/config/cluster.tfbackend"
plain_encryption='key_provider "pbkdf2" "test" {
  passphrase = "not-a-real-passphrase-for-tests"
}'
: >"$tmp/calls"
if STACKS_DIR="$tmp/plain" TF_ENCRYPTION="$plain_encryption" PLAN_ID=105-1 run plan cluster; then fail "uploaded an unencrypted plan"; fi
grep -q 'not encrypted' "$tmp/out" || fail "unencrypted plan not named"
if grep -q '^aws ' "$tmp/calls"; then fail "unencrypted plan reached S3"; fi

echo "== workflows"
python3 -B - "$root" <<'EOF'
import pathlib
import re
import sys

root = pathlib.Path(sys.argv[1])
infra = (root / ".github/workflows/infra.yml").read_text(encoding="utf-8")


def load(name):
    path = root / ".github/workflows" / name
    if not path.is_file():
        sys.exit(f"FAIL: {name} is missing")
    return re.sub(r"(?m)^\s*#.*\n", "", path.read_text(encoding="utf-8"))


def check(condition, message):
    if not condition:
        sys.exit(f"FAIL: {message}")


def job(text, name):
    match = re.search(rf"(?ms)^  {name}:\n(.*?)(?=^  \w[\w-]*:\n|\Z)", text.split("\njobs:\n", 1)[1])
    check(match, f"job {name} is missing")
    return match.group(1)


def triggers(text):
    block = re.search(r"(?m)^on:\n((?:  .*\n)+)", text).group(1)
    return set(re.findall(r"(?m)^  (\w+):", block))


apply, drift = load("infra-apply.yml"), load("infra-drift.yml")
for name, text in (("infra-apply.yml", apply), ("infra-drift.yml", drift)):
    uses = re.findall(r"uses: (\S+)", text)
    check(uses, f"{name}: no actions")
    for action in uses:
        check(re.search(r"@[0-9a-f]{40}$", action) and action in infra, f"{name}: {action} is not pinned as in infra.yml")
    for banned in ("upload-artifact", "actions/cache", "GITHUB_STEP_SUMMARY", "pull_request", "set -x", "TF_LOG"):
        check(banned not in text, f"{name}: {banned}")
    check(not re.search(r"\btofu (init|plan|apply|show)\b", text), f"{name}: tofu must run through the script")
    check(text.count("persist-credentials: false") == text.count("actions/checkout@"), f"{name}: credentials persisted")
    check(not re.search(r"(?m)^\s*run:.*\$\{\{", text), f"{name}: expression inside run")
    check("cache: false" in text and "timeout-minutes:" in text, f"{name}: cache or timeout")
    check(not re.search(r":\s*write\b", text), f"{name}: write permission")

check(triggers(apply) == {"workflow_dispatch"}, "apply must be manual only")
plan_job, apply_job = job(apply, "plan"), job(apply, "apply")
check("environment: prod-plan\n" in plan_job, "plan needs the prod-plan environment")
check(re.search(r"environment: prod\n", apply_job), "apply needs the protected prod environment")
check(re.search(r"needs: plan\n", apply_job), "apply must follow plan")
check("actions: read" in apply_job, "apply cannot read approvals")
for text in (plan_job, apply_job):
    check("github.ref == 'refs/heads/main'" in text, "only main may run")
check("infra.sh plan" in plan_job and "infra.sh apply" in apply_job, "jobs must call the script")
check("needs.plan.outputs.plan_sha256" in apply_job and "needs.plan.outputs.plan_key" in apply_job, "apply must take the saved plan")
check(not re.search(r"(?m)^\s+ref:", apply + drift), "a ref checkout prints the private commit subject")
for name in ("infra-apply.yml", "infra-drift.yml"):
    raw = (root / ".github/workflows" / name).read_text(encoding="utf-8")
    check(not re.search(r"[\u0400-\u04FF]", raw), f"{name}: comments must be in English")
check("cancel-in-progress: false" in apply, "an apply must not be cancelled")

check(triggers(drift) == {"schedule", "workflow_dispatch"}, "drift runs daily")
check(re.search(r'cron: "\d+ \d+ \* \* \*"', drift), "drift is not daily")
check("infra.sh drift" in drift and "infra.sh apply" not in drift, "drift only plans")
check("stack: [cluster, services]" in drift, "drift must cover both states")
check("environment: prod-plan\n" in drift, "drift has no approval gate")
check("vars.INFRA_PIPELINES" in drift, "unconfigured schedule must be skipped")
EOF

echo "infra pipelines: ok"
