#!/usr/bin/env bash
# Перевіряє конфігурацію вузлів prod без хмари та без кластера.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/../.."

fail() {
  echo "FAIL: $*" >&2
  exit 1
}

schematic=talos/prod/gpu-schematic.yaml
[[ -f "$schematic" ]] || fail "$schematic: немає опису образу GPU"

# ID schematic у Image Factory дорівнює sha256 канонічного файла, тому коментарів у ньому немає.
gpu_id="$(sha256sum "$schematic" | cut -d' ' -f1)"

for extension in nvidia-open-gpu-kernel-modules nvidia-container-toolkit nvidia-fabricmanager; do
  grep -Eq "^ +- siderolabs/$extension-production\$" "$schematic" ||
    fail "$schematic: потрібне $extension з гілки production"
done
if grep -Eq 'nonfree-kmod|-lts$' "$schematic"; then
  fail "$schematic: змішані гілки або типи модулів драйвера"
fi

echo "PASS: образ GPU, schematic $gpu_id"

config=talos/prod
[[ -x "$config/generate.sh" ]] || fail "$config/generate.sh: немає генератора конфігурації"

mkdir -p .local
work="$(mktemp -d "$PWD/.local/talos-prod-test.XXXXXX")"
trap 'rm -rf "$work"' EXIT

endpoint=https://10.10.1.11:6443
"$config/generate.sh" "$endpoint" "$work" shared:h200 shared-preemptible:h200 code:h200 >/dev/null

controlplane="$work/controlplane.yaml"
pool="$work/shared.yaml"
[[ -f "$controlplane" && -f "$pool" ]] || fail "не створені конфігурації вузлів"

# Виводяться лише назви перевірок, бо файли містять ключі.
has() { grep -Eq -- "$2" "$1" || fail "$(basename "$1"): очікується $3"; }
lacks() { ! grep -Eq -- "$2" "$1" || fail "$(basename "$1"): не має бути $3"; }

for file in "$controlplane" "$pool"; do
  has "$file" '^filesystemType: virtiofs$' "спільна файлова система ваг"
  has "$file" 'tag: weights$' "mount tag weights"
  # Межа cloud_init_user_data в Nebius.
  (($(wc -c <"$file") <= 32768)) || fail "$(basename "$file"): більше 32768 байтів"
done

lacks "$controlplane" '^kind: KubeFlannelCNIConfig$' "вбудований CNI"
lacks "$controlplane" 'kube-proxy:v' "kube-proxy"
lacks "$controlplane" 'node-role.kubernetes.io/control-plane: NoSchedule' "заборона подів на системних вузлах"
has "$controlplane" 'factory\.talos\.dev/nocloud-installer/376567988ad370138ad8b2698212367b8edcb69b5fd68c80be1f2ec7d603b4ba:v1\.14\.9@sha256:[0-9a-f]{64}$' "закріплений installer без розширень"
lacks "$controlplane" '^kind: KernelModuleConfig$' "модулі GPU"

has "$pool" "factory\\.talos\\.dev/nocloud-installer/$gpu_id:v1\\.14\\.9@sha256:[0-9a-f]{64}\$" "installer того самого schematic"
for module in nvidia nvidia_uvm nvidia_drm nvidia_modeset; do
  has "$pool" "^name: $module\$" "модуль ядра $module"
done
# shellcheck disable=SC2016
has "$pool" 'provider-id: .?\$\{PROVIDER_ID\}' 'providerID, який підставляє адаптер'
# shellcheck disable=SC2016
has "$pool" '^hostname: .?\$\{NODE_NAME\}' 'назва сервера, яку підставляє адаптер'
has "$pool" 'ai-platform/pool: shared$' "мітка пулу"
# Time-slicing only on the general pool (005 T037); a dedicated pool gives a pod whole cards.
slicing='nvidia\.com/device-plugin\.config: shared$'
has "$pool" "$slicing" "time-slicing label of the general pool"
has "$work/shared-preemptible.yaml" "$slicing" "time-slicing label of the preemptible general pool"
lacks "$work/code.yaml" 'nvidia\.com/device-plugin\.config' "time-slicing label on a dedicated pool"
lacks "$controlplane" 'nvidia\.com/device-plugin\.config' "time-slicing label on system nodes"
has "$pool" 'ai-platform/gpu-type: h200$' "мітка типу GPU"
has "$pool" 'key: nvidia.com/gpu$' "taint GPU"

# Валідатор бачить те, що отримає вузол після підстановки адаптером.
# shellcheck disable=SC2016
sed -e 's|\${PROVIDER_ID}|nebius://computeinstance-e00test|' -e 's|\${NODE_NAME}|example-shared-1|' "$pool" >"$work/rendered.yaml"
for file in "$controlplane" "$work/rendered.yaml"; do
  talosctl validate --mode cloud --strict --config "$file" >/dev/null || fail "$(basename "$file"): talosctl validate"
done

# Повторний запуск не міняє секретів кластера.
first="$(sha256sum "$work/secrets.yaml")"
"$config/generate.sh" "$endpoint" "$work" shared:h200 >/dev/null
[[ "$(sha256sum "$work/secrets.yaml")" == "$first" ]] || fail "повторний запуск перестворив секрети"
[[ "$(stat -c %a "$work/secrets.yaml")" == 600 ]] || fail "secrets.yaml доступний не лише власнику"

if "$config/generate.sh" "$endpoint" "$work" broken >/dev/null 2>&1; then
  fail "прийнято пул без типу GPU"
fi

echo "PASS: конфігурація вузлів prod"
