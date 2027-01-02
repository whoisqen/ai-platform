#!/usr/bin/env bash
# make demo: chat, permissions and masking on this computer, then the live checks of the local cluster with scaling.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/../.."

mode=${1:-all}
case $mode in
  all | offline | cluster) ;;
  *) echo "usage: demo.sh [all | offline | cluster]" >&2; exit 2 ;;
esac

if [[ $mode != cluster ]]; then
  for tool in go openssl python3; do
    command -v "$tool" >/dev/null || { echo "demo.sh: $tool is not installed (run through mise exec)" >&2; exit 1; }
  done
  mkdir -p .local/demo/bin
  go -C apps/mcp-servers build -o "$PWD/.local/demo/bin/" ./cmd/search ./cmd/calc ./cmd/audit
  python3 -B scripts/local/demo_scenario.py .local/demo/bin
fi

[[ $mode != offline ]] || exit 0
tests/e2e/demo_test.sh
# sign-in and department search exist only in the local profile
[[ ${PROFILE:-local} != local ]] || python3 -B tests/e2e/chat_demo.py
