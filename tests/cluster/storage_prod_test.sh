#!/usr/bin/env bash
# Перевіряє опис CSI-драйвера prod без кластера: версії, digest, шлях даних і права.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/../.."

fail() {
  echo "FAIL: $*" >&2
  exit 1
}

chart=platform/data/storage/prod
[[ -f "$chart/Chart.yaml" ]] || fail "$chart: немає опису CSI-драйвера"

mkdir -p .local
work="$(mktemp -d "$PWD/.local/storage-prod-test.XXXXXX")"
trap 'rm -rf "$work"' EXIT

# Залежність завантажується в копію, щоб архів не потрапив у репозиторій.
cp -R "$chart" "$work/chart"
helm dependency build "$work/chart" >/dev/null
echo "45029f21afbba042ff8a3e8c243775b76d9865043254154081487e65b24bdd8c  $work/chart/charts/csi-mounted-fs-path-0.1.10.tgz" |
  sha256sum --check --status || fail "архів чарта не збігається із закріпленою сумою"
helm template storage "$work/chart" --namespace storage >"$work/rendered.yaml"
out="$work/rendered.yaml"

images="$(sed -nE 's/^ +(- )?image: "?([^"]+)"?$/\2/p' "$out")"
[[ "$(wc -l <<<"$images")" -eq 5 ]] || fail "очікується 5 образів"
if grep -Ev '@sha256:[0-9a-f]{64}$' <<<"$images"; then
  fail "образи без digest"
fi
# Сторонні образи беруться з реєстрів їхніх розробників.
if grep -Ev '^(registry\.k8s\.io/sig-storage/|cr\.eu-north1\.nebius\.cloud/mk8s/csi-mounted-fs-path:)' <<<"$images"; then
  fail "образ не з реєстру розробника"
fi

grep -Eq 'path: /var/mnt/weights/csi-mounted-fs-path-data/$' "$out" || fail "дані не на спільній файловій системі"
grep -Eq '^  name: csi-mounted-fs-path-sc$' "$out" || fail "немає StorageClass csi-mounted-fs-path-sc"
grep -Eq 'pod-security\.kubernetes\.io/enforce: privileged$' "$out" || fail "простір імен без дозволу на privileged"
grep -Eq '^ +- operator: Exists$' "$out" || fail "драйвер не запуститься на вузлах із taint"
grep -q 'kube-apiserver' "$chart/network-policy.yaml" || fail "немає мережевої політики"

echo "PASS: CSI-драйвер prod"
