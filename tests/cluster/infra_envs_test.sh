#!/usr/bin/env bash
# Checks the OpenTofu environments without the cloud: state encryption, locking, mocked tests.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/../.."

fail() {
  echo "FAIL: $*" >&2
  exit 1
}

export TF_PLUGIN_CACHE_DIR="${TF_PLUGIN_CACHE_DIR:-$PWD/.local/tofu-plugins}"
mkdir -p .local "$TF_PLUGIN_CACHE_DIR"
# A separate TF_DATA_DIR so as not to touch the real initialization with a backend.
work="$(mktemp -d "$PWD/.local/infra-envs-test.XXXXXX")"
trap 'rm -rf "$work"' EXIT

# A one-time passphrase for this run only.
passphrase="$(head -c 24 /dev/urandom | base64 | tr -d '/+=')"
encryption="key_provider \"pbkdf2\" \"state\" { passphrase = \"$passphrase\" }
method \"aes_gcm\" \"state\" { keys = key_provider.pbkdf2.state }
state { method = method.aes_gcm.state }
plan { method = method.aes_gcm.state }
remote_state_data_sources {
  default { method = method.aes_gcm.state }
}"

value() {
  sed -n "s/^$2 *= *\"\(.*\)\"$/\1/p" "$1"
}
# The prod examples are consistent with each other: non-empty names and networks, the state bucket derived from the name.
for key in name project_id backup_project_id cidr subnet_cidr; do
  [[ -n "$(value infra/envs/prod/cluster/terraform.tfvars.example "$key")" ]] || fail "prod example: empty $key"
done
bucket="$(value infra/envs/prod/cluster/terraform.tfvars.example name)-state"
stacks="cluster services netbird-rules github datadog"
for stack in $stacks; do
  [[ "$(value "infra/envs/prod/$stack/backend.tfbackend.example" bucket)" == "$bucket" ]] ||
    fail "infra/envs/prod/$stack: the state bucket in the example is not $bucket"
done
[[ "$(value infra/envs/prod/services/terraform.tfvars.example state_bucket)" == "$bucket" ]] ||
  fail "infra/envs/prod/services: state_bucket in the example is not $bucket"

for stack in $stacks; do
  root="infra/envs/prod/$stack"
  [[ -f "$root/main.tf" ]] || fail "$root: no environment"
  grep -q 'backend "s3"' "$root/versions.tf" || fail "$root: the state is not in S3"
  grep -Eq 'use_lockfile += true' "$root/versions.tf" || fail "$root: the state has no locking"
  grep -Eq "^key += \"prod/$stack.tfstate\"" "$root/backend.tfbackend.example" ||
    fail "$root: wrong state key in the example"
  export TF_DATA_DIR="$work/$stack"

  [[ "$(grep -c 'enforced = true' "$root/versions.tf")" == 2 ]] || fail "$root: state and plan encryption is not enforced"
  TF_ENCRYPTION="$encryption" tofu -chdir="$root" init -backend=false -input=false -lockfile=readonly -no-color >/dev/null
  # Without TF_ENCRYPTION the plan must stop on the encryption requirement.
  if out="$(unset TF_ENCRYPTION && tofu -chdir="$root" plan -input=false -no-color 2>&1)"; then
    fail "$root: the plan passed without state encryption"
  fi
  grep -Eq '^ +[0-9]+: +(state|plan) \{' <<<"$out" || fail "$root: the plan stopped for a reason other than encryption"
  TF_ENCRYPTION="$encryption" tofu -chdir="$root" validate -no-color
  TF_ENCRYPTION="$encryption" tofu -chdir="$root" test -no-color
done

# Relocation (009 T009): the same cluster root planned for another location and GPU type.
# FR-003: a region written in the root or a module would break relocation while the root plan still passes
literal=$(grep -nE '^[[:space:]]*(backup_)?region[[:space:]]*=[[:space:]]*"' infra/envs/prod/cluster/*.tf infra/modules/*/*.tf || true)
[[ -z $literal ]] || fail "a region is written in code: $literal"
relocation=infra/envs/prod/tests/relocation.tftest.hcl
[[ -f $relocation ]] || fail "$relocation: no relocation test"
export TF_DATA_DIR="$work/cluster"
TF_ENCRYPTION="$encryption" tofu -chdir=infra/envs/prod/cluster init -backend=false -input=false -lockfile=readonly -no-color -test-directory=../tests >/dev/null
TF_ENCRYPTION="$encryption" tofu -chdir=infra/envs/prod/cluster test -no-color -test-directory=../tests

# The one-time Keycloak step keeps a local state, which must be encrypted too.
root=infra/envs/prod/keycloak-bootstrap
grep -q 'backend "local"' "$root/versions.tf" || fail "$root: the state is not local"
[[ "$(grep -c 'enforced = true' "$root/versions.tf")" == 2 ]] || fail "$root: state and plan encryption is not enforced"
export TF_DATA_DIR="$work/keycloak-bootstrap"
TF_ENCRYPTION="$encryption" tofu -chdir="$root" init -backend=false -input=false -lockfile=readonly -no-color >/dev/null
TF_ENCRYPTION="$encryption" tofu -chdir="$root" validate -no-color
TF_ENCRYPTION="$encryption" tofu -chdir="$root" test -no-color

echo "PASS: prod environment"
