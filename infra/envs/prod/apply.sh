#!/usr/bin/env bash
# Plans and applies one prod state by hand after a confirmation and measures the time (SC-007).
set -euo pipefail

die() {
  echo "apply: $*" >&2
  exit 1
}

[[ $# -eq 1 && "$1" =~ ^(cluster|services)$ ]] || die "usage: $0 cluster|services"
stack="$1"

[[ -z "${CI:-}${GITHUB_ACTIONS:-}" ]] || die "not for CI, the plan would reach a public log; use infra-apply"
for name in CONFIG_DIR TF_ENCRYPTION; do
  [[ -n "${!name:-}" ]] || die "$name is not set"
done
[[ "$stack" != services || -n "${KEYCLOAK_CLIENT_SECRET:-}" ]] ||
  die "KEYCLOAK_CLIENT_SECRET is not set: do the manual keycloak-bootstrap step first (infra/modules/keycloak/README.md)"

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd -P)"
dir="${STACKS_DIR:-$root/infra/envs/prod}/$stack"
config="$(cd "$CONFIG_DIR" && pwd -P)" || die "CONFIG_DIR is not a directory"
[[ "$config/" != "$root/"* ]] || die "CONFIG_DIR must be outside the repository"
times="${INFRA_TIMES_FILE:-$root/.local/infra-apply-times}"
limit=7200

[[ ! -e "$dir/errored.tfstate" ]] ||
  die "$dir/errored.tfstate exists, recover it first (docs/runbooks/infra-apply.md)"

# Before the state bucket exists, the local backend of backend_override.tf takes no backend config.
backend=(-backend-config="$config/$stack.tfbackend")
first=no
if [[ "$stack" == cluster && -f "$dir/backend_override.tf" ]]; then
  grep -q 'backend "local"' "$dir/backend_override.tf" || die "backend_override.tf is not a local backend"
  backend=()
  first=yes
fi
# A state left by the first run and not migrated would be missed, and everything planned again.
[[ "$first" == yes || ! -s "$dir/terraform.tfstate" ]] ||
  die "$dir/terraform.tfstate exists: migrate the local state, then delete the file (infra/envs/README.md)"

unset TF_WORKSPACE TF_LOG TF_LOG_CORE TF_LOG_PROVIDER TF_CLI_ARGS TF_CLI_ARGS_init TF_CLI_ARGS_plan TF_CLI_ARGS_apply
umask 077
mkdir -p "$(dirname "$times")"
export TF_PLUGIN_CACHE_DIR="${TF_PLUGIN_CACHE_DIR:-$root/.local/tofu-plugins}"
mkdir -p "$TF_PLUGIN_CACHE_DIR"
work="$(mktemp -d "${TMPDIR:-/tmp}/infra-apply.XXXXXX")"
export TF_DATA_DIR="$work/data"
planfile="$work/$stack.tfplan"
spent=0
applying=""
result=failed

# Records every run that reached apply, including a failed or interrupted one.
finish() {
  [[ -z "$applying" ]] || echo "$stack $((spent + SECONDS - applying)) $result" >>"$times"
  rm -rf "$work"
}
trap finish EXIT

duration() { echo "$(($1 / 3600))h $(($1 % 3600 / 60))m $(($1 % 60))s"; }

report() {
  local name seconds total=0 done_states=0 verdict=incomplete
  for name in cluster services; do
    seconds="$(awk -v s="$name" '$1 == s { sum += $2; if ($3 == "ok") ok = 1 } END { if (ok) print sum + 0 }' "$times")"
    if [[ -n "$seconds" ]]; then
      echo "$name: $(duration "$seconds")"
      done_states=$((done_states + 1))
    else
      echo "$name: not applied yet"
    fi
  done
  total="$(awk '{ sum += $2 } END { print sum + 0 }' "$times")"
  ((done_states < 2)) || verdict=within
  ((total <= limit)) || verdict=exceeds
  echo "total: $(duration "$total"), limit $(duration "$limit") (SC-007): $verdict"
}

started=$SECONDS
tofu -chdir="$dir" init -input=false -lockfile=readonly ${backend[@]+"${backend[@]}"} || die "tofu init failed"
status=0
tofu -chdir="$dir" plan -input=false -lock-timeout=10m -detailed-exitcode \
  -var-file="$config/$stack.tfvars" -out="$planfile" || status=$?
case "$status" in
  0)
    echo "apply: no changes in $stack, nothing applied"
    exit 0
    ;;
  2) ;;
  *) die "tofu plan failed (exit $status)" ;;
esac
# An unencrypted OpenTofu plan is a zip archive.
[[ "$(head -c 2 "$planfile")" != PK ]] || die "the plan is not encrypted, check TF_ENCRYPTION"
# The same guard as in the pipeline: a plan that deletes the Keycloak realm is refused.
tofu -chdir="$dir" show -json "$planfile" >"$work/plan.json" || die "tofu show failed"
python3 -B "$root/scripts/checks/infra_policy.py" --plan "$work/plan.json" ||
  die "the policy check rejected the plan or did not run"
spent=$((SECONDS - started))

printf 'Apply this plan to prod/%s? Type yes: ' "$stack"
answer=""
read -r answer || true
[[ "$answer" == yes ]] || die "not confirmed, nothing applied"

applying=$SECONDS
status=0
tofu -chdir="$dir" apply -input=false -lock-timeout=10m "$planfile" || status=$?
[[ ! -e "$dir/errored.tfstate" ]] ||
  die "the state was not written: keep $dir/errored.tfstate, do not apply again (docs/runbooks/infra-apply.md)"
((status == 0)) || die "tofu apply failed (exit $status)"
result=ok
finish
applying=""
trap - EXIT

report
[[ "$first" == no ]] ||
  echo "apply: the state is local; remove backend_override.tf and run tofu init -migrate-state (infra/envs/README.md)"
