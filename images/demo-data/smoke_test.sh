#!/usr/bin/env bash
# Перевіряє образ demo-data: smoke_test.sh <образ>
set -euo pipefail

image=${1:?вкажіть образ}
docker image inspect "$image" >/dev/null

docker run --rm --network none --read-only --memory 64m --memory-swap 64m "$image" sh -ec '
  [ "$(id -u)" -ne 0 ] || { echo "образ працює від root"; exit 1; }
  count=0
  for file in $(find /demo-data -type f -name "*.md"); do
    grep -q "Синтетичний документ" "$file" || { echo "без позначки: $file"; exit 1; }
    count=$((count + 1))
  done
  [ "$count" -ge 4 ] || { echo "замало документів: $count"; exit 1; }
  for group in support sales; do
    [ -d "/demo-data/$group" ] || { echo "немає відділу $group"; exit 1; }
  done
  [ -s /demo-questions/questions.json ] || { echo "немає набору питань"; exit 1; }
  [ -z "$(find /demo-data -type f ! -name "*.md")" ] || { echo "у документах є зайві файли"; exit 1; }
  echo "OK: $count синтетичних документів, uid $(id -u)"
'
