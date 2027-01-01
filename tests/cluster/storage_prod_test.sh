#!/usr/bin/env bash
# Checks the prod CSI driver definition without a cluster: versions, digests, data path and permissions.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/../.."

fail() {
  echo "FAIL: $*" >&2
  exit 1
}

chart=platform/data/storage/prod
[[ -f "$chart/Chart.yaml" ]] || fail "$chart: no CSI driver definition"

mkdir -p .local
work="$(mktemp -d "$PWD/.local/storage-prod-test.XXXXXX")"
trap 'rm -rf "$work"' EXIT

# The dependency is downloaded into a copy so that the archive does not end up in the repository.
cp -R "$chart" "$work/chart"
helm dependency build "$work/chart" >/dev/null
echo "45029f21afbba042ff8a3e8c243775b76d9865043254154081487e65b24bdd8c  $work/chart/charts/csi-mounted-fs-path-0.1.10.tgz" |
  sha256sum --check --status || fail "the chart archive does not match the pinned checksum"
helm template storage "$work/chart" --namespace storage >"$work/rendered.yaml"
out="$work/rendered.yaml"

images="$(sed -nE 's/^ +(- )?image: "?([^"]+)"?$/\2/p' "$out")"
[[ "$(wc -l <<<"$images")" -eq 5 ]] || fail "expected 5 images"
if grep -Ev '@sha256:[0-9a-f]{64}$' <<<"$images"; then
  fail "images without a digest"
fi
# Third-party images are taken from the registries of their developers.
if grep -Ev '^(registry\.k8s\.io/sig-storage/|cr\.eu-north1\.nebius\.cloud/mk8s/csi-mounted-fs-path:)' <<<"$images"; then
  fail "an image is not from the developer's registry"
fi

grep -Eq 'path: /var/mnt/weights/csi-mounted-fs-path-data/$' "$out" || fail "the data is not on the shared filesystem"
grep -Eq '^  name: csi-mounted-fs-path-sc$' "$out" || fail "no StorageClass csi-mounted-fs-path-sc"
grep -Eq 'pod-security\.kubernetes\.io/enforce: privileged$' "$out" || fail "the namespace does not allow privileged"
grep -Eq '^ +- operator: Exists$' "$out" || fail "the driver will not start on tainted nodes"
grep -q 'kube-apiserver' "$chart/network-policy.yaml" || fail "no network policy"

echo "PASS: prod CSI driver"
