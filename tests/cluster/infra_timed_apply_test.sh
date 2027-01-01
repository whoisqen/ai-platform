#!/usr/bin/env bash
# Runs infra/envs/prod/apply.sh with stubbed tofu and python3; no cloud and no real OpenTofu.
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
script="$root/infra/envs/prod/apply.sh"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

fail() {
  echo "FAIL: $*" >&2
  [[ ! -f "$tmp/out" ]] || sed 's/^/  | /' "$tmp/out" >&2
  exit 1
}

[[ -x "$script" ]] || fail "infra/envs/prod/apply.sh is missing"

unset CI GITHUB_ACTIONS TF_LOG TF_DATA_DIR TF_CLI_ARGS KEYCLOAK_CLIENT_SECRET

mkdir -p "$tmp/bin" "$tmp/stacks/cluster" "$tmp/stacks/services" "$tmp/config" "$tmp/work"

cat >"$tmp/bin/tofu" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
echo "tofu $*" >>"$FAKE_DIR/calls"
echo "${TF_WORKSPACE:-}${TF_LOG_CORE:-}${TF_LOG_PROVIDER:-}" >>"$FAKE_DIR/inherited"
dir="${1#-chdir=}"
command="$2"
case "$command" in
  init) ;;
  plan)
    sleep 1
    for arg in "$@"; do [[ "$arg" != -out=* ]] || out="${arg#-out=}"; done
    stat -c %a "$(dirname "$out")" >"$FAKE_DIR/mode"
    echo "${FAKE_PLAN_CONTENT:-encrypted-plan}" >"$out"
    exit "${FAKE_PLAN_STATUS:-2}"
    ;;
  show) echo '{"planned_values": {}}' ;;
  apply)
    sleep 1
    cp "${@: -1}" "$FAKE_DIR/applied"
    [[ -z "${FAKE_ERRORED:-}" ]] || echo state >"$dir/errored.tfstate"
    exit "${FAKE_APPLY_STATUS:-0}"
    ;;
  *) exit 3 ;;
esac
EOF
cat >"$tmp/bin/python3" <<'EOF'
#!/usr/bin/env bash
echo "python3 $*" >>"$FAKE_DIR/calls"
exit "${FAKE_POLICY_STATUS:-0}"
EOF
chmod +x "$tmp/bin/tofu" "$tmp/bin/python3"

for stack in cluster services; do
  touch "$tmp/config/$stack.tfbackend" "$tmp/config/$stack.tfvars"
done

export PATH="$tmp/bin:$PATH" FAKE_DIR="$tmp" TMPDIR="$tmp/work"
export STACKS_DIR="$tmp/stacks" CONFIG_DIR="$tmp/config" INFRA_TIMES_FILE="$tmp/times"
export TF_ENCRYPTION=stub-encryption

run() { "$script" "$@" >"$tmp/out" 2>&1; }
yes_run() { run "$@" <<<yes; }
reset() { rm -f "$tmp/calls" "$tmp/applied" "$tmp/times" "$tmp/mode"; }
called() { grep -q "$1" "$tmp/calls" 2>/dev/null; }
clean() { [[ -z "$(ls -A "$tmp/work")" ]] || fail "temporary files were left"; }
recorded() { awk -v s="$1" -v r="$2" '$1 == s && $3 == r { print $2 }' "$tmp/times"; }

echo "== bad arguments and missing settings stop before tofu"
reset
for args in "" "both" "cluster services"; do
  # shellcheck disable=SC2086
  if yes_run $args; then fail "accepted arguments '$args'"; fi
done
if TF_ENCRYPTION='' yes_run cluster; then fail "ran without TF_ENCRYPTION"; fi
grep -q 'TF_ENCRYPTION is not set' "$tmp/out" || fail "no reason for refusal"
if CONFIG_DIR="$root/infra" yes_run cluster; then fail "accepted a config dir inside the repository"; fi
if CI=true yes_run cluster; then fail "ran in CI, where the log is public"; fi
if yes_run services; then fail "services ran without the Keycloak bootstrap secret"; fi
grep -q 'keycloak-bootstrap' "$tmp/out" || fail "the manual step is not named"
[[ ! -f "$tmp/calls" ]] || fail "tofu was called"

echo "== applies exactly the saved plan and records the time without the wait at the prompt"
reset
(sleep 6; echo yes) | run cluster || fail "cluster apply failed"
[[ "$(cat "$tmp/applied")" == encrypted-plan ]] || fail "the applied plan is not the saved one"
[[ "$(cat "$tmp/mode")" == 700 ]] || fail "the plan directory is not private"
called "init .*-lockfile=readonly .*-backend-config=$tmp/config/cluster.tfbackend" || fail "wrong init"
called "plan .*-var-file=$tmp/config/cluster.tfvars" || fail "wrong plan"
if called -auto-approve; then fail "-auto-approve was used"; fi
seconds="$(recorded cluster ok)"
[[ "$seconds" -ge 2 && "$seconds" -le 4 ]] || fail "recorded '$seconds' s, expected 2..4"
grep -q 'services: not applied yet' "$tmp/out" || fail "services not reported as missing"
grep -q 'limit 2h 0m 0s (SC-007): incomplete' "$tmp/out" || fail "no verdict for a partial run"
clean

echo "== the second state completes the total"
KEYCLOAK_CLIENT_SECRET=stub yes_run services || fail "services apply failed"
[[ -n "$(recorded services ok)" ]] || fail "services time not recorded"
grep -q '(SC-007): within' "$tmp/out" || fail "total not within the limit"

echo "== a total over 2 hours is reported"
echo "cluster 7200 failed" >>"$tmp/times"
KEYCLOAK_CLIENT_SECRET=stub yes_run services || fail "services apply failed"
grep -q '(SC-007): exceeds' "$tmp/out" || fail "an exceeded limit is not reported"

echo "== an inherited workspace or debug log does not reach tofu"
reset
TF_WORKSPACE=other TF_LOG_CORE=trace TF_LOG_PROVIDER=trace yes_run cluster || fail "cluster apply failed"
[[ -z "$(tr -d '\n' <"$tmp/inherited")" ]] || fail "TF_WORKSPACE or a TF_LOG_ variable reached tofu"

echo "== no confirmation, no apply"
for answer in no y ''; do
  reset
  if run cluster <<<"$answer"; then fail "answer '$answer' accepted"; fi
  if called ' apply '; then fail "applied after '$answer'"; fi
  [[ ! -f "$tmp/times" ]] || fail "a declined run was recorded"
  clean
done
if run cluster </dev/null; then fail "end of input accepted"; fi
if called ' apply '; then fail "applied without input"; fi

echo "== no changes, failed plan, unencrypted plan and policy violation do not apply"
reset
FAKE_PLAN_STATUS=0 yes_run cluster || fail "a plan without changes is not an error"
if called ' apply '; then fail "applied an empty plan"; fi
if FAKE_PLAN_STATUS=1 yes_run cluster; then fail "a failed plan passed"; fi
if FAKE_PLAN_CONTENT=PK-zip yes_run cluster; then fail "an unencrypted plan passed"; fi
if FAKE_POLICY_STATUS=1 yes_run cluster; then fail "a rejected plan passed"; fi
if called ' apply '; then fail "applied a refused plan"; fi
called 'python3 .*infra_policy.py --plan' || fail "the plan policy was not checked"
clean

echo "== a failed apply is counted and a leftover state blocks the next run"
reset
if FAKE_APPLY_STATUS=1 FAKE_ERRORED=1 yes_run cluster; then fail "a failed apply passed"; fi
[[ -n "$(recorded cluster failed)" ]] || fail "the failed attempt is not counted"
[[ -f "$tmp/stacks/cluster/errored.tfstate" ]] || fail "errored.tfstate was removed"
grep -q 'errored.tfstate' "$tmp/out" || fail "the user is not told about errored.tfstate"
clean
rm "$tmp/calls"
if yes_run cluster; then fail "ran over a leftover state"; fi
[[ ! -f "$tmp/calls" ]] || fail "tofu was called over a leftover state"
rm "$tmp/stacks/cluster/errored.tfstate"

echo "== the first cluster apply keeps a local state until the bucket exists"
reset
printf 'terraform {\n  backend "local" {}\n}\n' >"$tmp/stacks/cluster/backend_override.tf"
rm "$tmp/config/cluster.tfbackend"
yes_run cluster || fail "first apply failed"
if called -backend-config; then fail "backend config passed to the local backend"; fi
grep -q 'migrate-state' "$tmp/out" || fail "the migration step is not named"

echo "== a local state without backend_override.tf stops before tofu"
rm "$tmp/stacks/cluster/backend_override.tf"
touch "$tmp/config/cluster.tfbackend"
echo state >"$tmp/stacks/cluster/terraform.tfstate"
reset
if yes_run cluster; then fail "ran while the state is still local"; fi
grep -q 'migrate' "$tmp/out" || fail "the migration is not named"
[[ ! -f "$tmp/calls" ]] || fail "tofu was called"
: >"$tmp/stacks/cluster/terraform.tfstate"
yes_run cluster || fail "an empty leftover file blocked the run"

echo "PASS: timed apply"
