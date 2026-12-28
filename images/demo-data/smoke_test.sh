#!/usr/bin/env bash
# Checks the demo-data image: smoke_test.sh <image>
set -euo pipefail

image=${1:?specify the image}
docker image inspect "$image" >/dev/null

docker run --rm --network none --read-only --memory 64m --memory-swap 64m "$image" sh -ec '
  [ "$(id -u)" -ne 0 ] || { echo "the image runs as root"; exit 1; }
  count=0
  for file in $(find /demo-data -type f -name "*.md"); do
    grep -q "Синтетичний документ" "$file" || { echo "missing marker: $file"; exit 1; }
    count=$((count + 1))
  done
  [ "$count" -ge 4 ] || { echo "too few documents: $count"; exit 1; }
  for group in support sales; do
    [ -d "/demo-data/$group" ] || { echo "missing department $group"; exit 1; }
  done
  [ -s /demo-questions/questions.json ] || { echo "question set is missing"; exit 1; }
  [ -z "$(find /demo-data -type f ! -name "*.md")" ] || { echo "documents contain extra files"; exit 1; }
  echo "OK: $count synthetic documents, uid $(id -u)"
'
