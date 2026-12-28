#!/usr/bin/env bash
# Перевіряє середовища OpenTofu без хмари: шифрування стану, блокування, тести з імітацією.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/../.."

fail() {
  echo "FAIL: $*" >&2
  exit 1
}

export TF_PLUGIN_CACHE_DIR="${TF_PLUGIN_CACHE_DIR:-$PWD/.local/tofu-plugins}"
mkdir -p .local "$TF_PLUGIN_CACHE_DIR"
# Окремий TF_DATA_DIR, щоб не зачепити справжню ініціалізацію з backend.
work="$(mktemp -d "$PWD/.local/infra-envs-test.XXXXXX")"
trap 'rm -rf "$work"' EXIT

# Одноразовий пароль лише для цього запуску.
passphrase="$(head -c 24 /dev/urandom | base64 | tr -d '/+=')"
encryption="key_provider \"pbkdf2\" \"state\" { passphrase = \"$passphrase\" }
method \"aes_gcm\" \"state\" { keys = key_provider.pbkdf2.state }
state { method = method.aes_gcm.state }
plan { method = method.aes_gcm.state }
remote_state_data_sources {
  default { method = method.aes_gcm.state }
}"

# Приклади stage і prod не мають спільних назви, проєктів і мережі, інакше їхні бакети конфліктують.
value() {
  sed -n "s/^$2 *= *\"\(.*\)\"$/\1/p" "$1"
}
for key in name project_id backup_project_id cidr subnet_cidr; do
  prod="$(value infra/envs/prod/cluster/terraform.tfvars.example "$key")"
  stage="$(value infra/envs/stage/cluster/terraform.tfvars.example "$key")"
  [[ -n "$prod" && -n "$stage" && "$prod" != "$stage" ]] || fail "приклади stage і prod: однаковий або порожній $key"
done
for env in stage prod; do
  bucket="$(value "infra/envs/$env/cluster/terraform.tfvars.example" name)-state"
  for stack in cluster services; do
    [[ "$(value "infra/envs/$env/$stack/backend.tfbackend.example" bucket)" == "$bucket" ]] ||
      fail "infra/envs/$env/$stack: бакет стану в прикладі не $bucket"
  done
  [[ "$(value "infra/envs/$env/services/terraform.tfvars.example" state_bucket)" == "$bucket" ]] ||
    fail "infra/envs/$env/services: state_bucket у прикладі не $bucket"
done

for env in stage prod; do
  for stack in cluster services; do
    root="infra/envs/$env/$stack"
    [[ -f "$root/main.tf" ]] || fail "$root: немає середовища"
    grep -q 'backend "s3"' "$root/versions.tf" || fail "$root: стан не в S3"
    grep -Eq 'use_lockfile += true' "$root/versions.tf" || fail "$root: стан без блокування"
    grep -Eq "^key += \"$env/$stack.tfstate\"" "$root/backend.tfbackend.example" ||
      fail "$root: хибний ключ стану в прикладі"
    export TF_DATA_DIR="$work/$env-$stack"

    TF_ENCRYPTION="$encryption" tofu -chdir="$root" init -backend=false -input=false -lockfile=readonly -no-color >/dev/null
    # Без TF_ENCRYPTION план має зупинитися на вимозі шифрувати.
    if out="$(unset TF_ENCRYPTION && tofu -chdir="$root" plan -input=false -no-color 2>&1)"; then
      fail "$root: план пройшов без шифрування стану"
    fi
    grep -Eq '^ +[0-9]+: +(state|plan) \{' <<<"$out" || fail "$root: план зупинився не через шифрування"
    TF_ENCRYPTION="$encryption" tofu -chdir="$root" validate -no-color
    TF_ENCRYPTION="$encryption" tofu -chdir="$root" test -no-color
  done
done

echo "PASS: середовища stage і prod"
