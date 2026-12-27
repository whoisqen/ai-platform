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
