#!/usr/bin/env bash
# Runs the workday load with k6 and evaluates its summary; settings are in README.md.
set -euo pipefail

here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
root=$(cd "$here/../.." && pwd)

command -v k6 >/dev/null || { echo "FAIL: k6 is not on PATH; run through mise" >&2; exit 1; }
export SUMMARY=${SUMMARY:-$root/.local/load-summary.json}
mkdir -p "$(dirname "$SUMMARY")"
rm -f "$SUMMARY"

status=0
k6 run --quiet --no-usage-report "$here/workday.js" || status=$?
if [[ ! -s $SUMMARY ]]; then
  echo "FAIL: k6 exited with $status and wrote no summary" >&2
  exit 1
fi
python3 -I "$here/evaluate.py" "$SUMMARY" || status=1
exit "$status"
