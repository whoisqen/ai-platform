#!/usr/bin/env bash
# Перевіряє приклад застосунку без кластера: структуру, рендер, захист пода й політику образів.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/../.."

fail() {
  echo "FAIL: $*" >&2
  exit 1
}

chart=platform/delivery/example
app=clusters/local/apps/example.yaml
for file in "$chart/Chart.yaml" "$chart/values.yaml" "$chart/network-policy.yaml" "$chart/README.md" "$app"; do
  [[ -f "$file" ]] || fail "$file: немає файлу прикладу"
done

mkdir -p .local
work="$(mktemp -d "$PWD/.local/example-app-test.XXXXXX")"
trap 'rm -rf "$work"' EXIT
out="$work/rendered.yaml"
helm template example "$chart" --namespace example >"$out"

require() {
  grep -Eq -- "$1" "$out" || fail "$2"
}

require '^kind: Deployment$' "немає Deployment"
require '^kind: NetworkPolicy$' "мережева політика не потрапляє в рендер"
require 'runAsNonRoot: true' "под може працювати від root"
require 'readOnlyRootFilesystem: true' "файлова система доступна для запису"
require 'allowPrivilegeEscalation: false' "дозволено підвищення прав"
require 'limits:' "немає меж ресурсів"
require 'requests:' "немає запитів ресурсів"

# Argo CD має вказувати на той самий каталог і ту саму назву.
grep -Eq '^kind: Application$' "$app" || fail "$app: не Application"
grep -Eq '^  name: example$' "$app" || fail "$app: назва не збігається з каталогом"
grep -Eq "^    path: $chart\$" "$app" || fail "$app: шлях не вказує на $chart"

# Політика образів справді зіставляє Deployment: є успішна перевірка без відмов і пропусків.
policy=policies/images/public-images.yaml
kyverno apply "$policy" --resource "$out" >"$work/allowed.log" 2>&1 ||
  fail "образ прикладу відхилено: $(cat "$work/allowed.log")"
grep -Eq 'pass: [1-9][0-9]*, fail: 0, warn: 0, error: 0, skip: 0' "$work/allowed.log" ||
  fail "політика образів не перевірила приклад: $(cat "$work/allowed.log")"

sed -E 's/(image: .*)@sha256:[0-9a-f]{64}/\1/' "$out" >"$work/tag-only.yaml"
if kyverno apply "$policy" --resource "$work/tag-only.yaml" >"$work/denied.log" 2>&1; then
  fail "образ без digest не відхилено"
fi
grep -Eq 'fail: [1-9]' "$work/denied.log" || fail "відмова не від політики: $(cat "$work/denied.log")"

echo "PASS: приклад застосунку"
