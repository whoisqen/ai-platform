#!/usr/bin/env bash
# Runs restore-check.sh on a copy with stub tools and checks the weekly workflow; no cloud, no network.
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
script="$root/scripts/backup/restore-check.sh"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

fail() {
  echo "FAIL: $*" >&2
  [[ ! -f "$tmp/out" ]] || sed 's/^/  | /' "$tmp/out" >&2
  exit 1
}

[[ -x "$script" ]] || fail "scripts/backup/restore-check.sh is missing"

mkdir -p "$tmp/bin" "$tmp/repo/scripts/backup"
cp "$script" "$tmp/repo/scripts/backup/"

for tool in make aws nebius tofu kubectl; do
  cat >"$tmp/bin/$tool" <<'EOF'
#!/usr/bin/env bash
echo "$(basename "$0") $* MAKEFLAGS=${MAKEFLAGS:-} GNUMAKEFLAGS=${GNUMAKEFLAGS:-}" >>"$FAKE_DIR/calls"
echo "detail from $(basename "$0")"
exit "${FAKE_EXIT:-0}"
EOF
  chmod +x "$tmp/bin/$tool"
done
export PATH="$tmp/bin:$PATH" FAKE_DIR="$tmp"

run() {
  : >"$tmp/calls"
  status=0
  "$tmp/repo/scripts/backup/restore-check.sh" "$@" >"$tmp/out" 2>&1 || status=$?
}
last() { tail -n 1 "$tmp/out"; }
with_target() { printf 'test-restore:\n\ttrue\n' >"$tmp/repo/Makefile"; }
without_target() { printf 'test-restore-mongo:\n\ttrue\n' >"$tmp/repo/Makefile"; }

echo "== local without make test-restore is a failure"
without_target
for args in "" local; do
  run $args
  [[ "$status" != 0 ]] || fail "reported success without a restore test"
  [[ "$(last)" == "failure: make test-restore does not exist"* ]] || fail "reason is not named"
  [[ ! -s "$tmp/calls" ]] || fail "something was run without the target"
done

echo "== local runs make test-restore and reports its result"
with_target
run local
[[ "$status" == 0 && "$(last)" == success ]] || fail "a passing restore test is not success"
grep -q "^make -C $tmp/repo test-restore " "$tmp/calls" || fail "make test-restore was not run"
FAKE_EXIT=1 run local
[[ "$status" != 0 && "$(last)" == failure ]] || fail "a failing restore test is not failure"

echo "== inherited make flags cannot turn the run into a dry run"
MAKEFLAGS=n run local
grep -q ' MAKEFLAGS= ' "$tmp/calls" || fail "MAKEFLAGS reached make"
GNUMAKEFLAGS=-n run local
grep -q 'GNUMAKEFLAGS=$' "$tmp/calls" || fail "GNUMAKEFLAGS reached make"

echo "== prod without a temporary cluster is a failure and touches nothing"
run prod
[[ "$status" != 0 ]] || fail "prod reported success"
[[ "$(cat "$tmp/out")" == "failure: RESTORE_KUBECONFIG is not set, there is no temporary cluster to restore into" ]] ||
  fail "prod must print one failure line"
[[ ! -s "$tmp/calls" ]] || fail "prod ran a tool"

cat >"$tmp/bin/kubectl" <<'EOF'
#!/usr/bin/env bash
echo "kubectl $* KUBECONFIG=${KUBECONFIG:-}" >>"$FAKE_DIR/calls"
echo "detail from kubectl" >&2
case " $* " in
  *" get namespace argocd "*) [[ -z ${FAKE_ARGOCD:-} ]] || echo namespace/argocd ;;
  *" get secret "*) [[ -z ${FAKE_NO_SECRET:-} ]] || exit 1 ;;
  *" get job "*) printf '%s' "${FAKE_JOB-Complete}" ;;
  *" apply "*) [[ -z ${FAKE_APPLY_FAILS:-} ]] || exit 1 ;;
esac
EOF
cat >"$tmp/bin/helm" <<'EOF'
#!/usr/bin/env bash
echo "helm $*" >>"$FAKE_DIR/calls"
echo "kind: Job"
EOF
chmod +x "$tmp/bin/kubectl" "$tmp/bin/helm"
: >"$tmp/temporary"
export RESTORE_KUBECONFIG="$tmp/temporary" RESTORE_S3_FQDN=storage.example.test RESTORE_TIMEOUT=2 RESTORE_POLL=1
removed() { [[ "$(tail -n 1 "$tmp/calls")" == "kubectl -n restore-check delete -f "* ]]; }

echo "== prod without the restore job in the chart is a failure"
run prod
[[ "$status" != 0 && "$(last)" == "failure: the restore job is missing"* ]] || fail "reason is not named"
[[ ! -s "$tmp/calls" ]] || fail "ran a tool without the job"
mkdir -p "$tmp/repo/platform/data/backup/templates"
: >"$tmp/repo/platform/data/backup/templates/restore.yaml"

echo "== a completed job is success, and it is removed"
run prod
[[ "$status" == 0 && "$(cat "$tmp/out")" == success ]] || fail "a completed job is not a single success line"
render="helm template restore-check $tmp/repo/platform/data/backup --namespace restore-check"
render+=" --set restore.enabled=true --set-string s3.fqdn=storage.example.test --show-only templates/restore.yaml"
grep -qxF "$render" "$tmp/calls" || fail "the job is not rendered from the chart"
! grep '^kubectl' "$tmp/calls" | grep -qv "KUBECONFIG=$tmp/temporary$" || fail "another cluster was used"
removed || fail "the job is left behind"

echo "== a failed or unfinished job is a failure without tool output"
for state in Failed ""; do
  FAKE_JOB="$state" run prod
  [[ "$status" != 0 && "$(wc -l <"$tmp/out")" == 1 && "$(last)" == "failure: "* ]] || fail "state '$state' is not one failure line"
  removed || fail "the job is left behind"
done
FAKE_APPLY_FAILS=1 run prod
[[ "$status" != 0 && "$(wc -l <"$tmp/out")" == 1 && "$(last)" == "failure: "* ]] || fail "a failed apply is not a failure"

echo "== the prod cluster and a cluster without the read key are refused"
FAKE_ARGOCD=1 run prod
[[ "$status" != 0 && "$(last)" == *"Argo CD"* ]] || fail "a cluster with Argo CD was accepted"
! grep -q apply "$tmp/calls" || fail "something was applied"
FAKE_NO_SECRET=1 run prod
[[ "$status" != 0 && "$(last)" == *"backup-s3-read"* ]] || fail "the missing Secret is not named"
! grep -q apply "$tmp/calls" || fail "something was applied"

echo "== a bad storage name is refused"
RESTORE_S3_FQDN="a.example.test,restore.query=x" run prod
[[ "$status" != 0 && ! -s "$tmp/calls" ]] || fail "a value with a comma was accepted"
unset RESTORE_KUBECONFIG RESTORE_S3_FQDN RESTORE_TIMEOUT RESTORE_POLL

echo "== unknown arguments are a failure"
for args in other "local extra"; do
  run $args
  [[ "$status" != 0 && "$(last)" == failure* ]] || fail "accepted '$args'"
  [[ ! -s "$tmp/calls" ]] || fail "'$args' ran a tool"
done

echo "== workflow"
python3 -B - "$root" <<'EOF'
import pathlib
import re
import sys

workflows = pathlib.Path(sys.argv[1]) / ".github" / "workflows"


def check(condition, message):
    if not condition:
        sys.exit(f"FAIL: {message}")


path = workflows / "restore-check.yml"
check(path.is_file(), "restore-check.yml is missing")
text = re.sub(r"(?m)^\s*#.*\n", "", path.read_text(encoding="utf-8"))
pinned = (workflows / "infra.yml").read_text(encoding="utf-8")

on = re.search(r"(?m)^on:\n((?:  .*\n)+)", text).group(1)
check(set(re.findall(r"(?m)^  (\w+):", on)) == {"schedule", "workflow_dispatch"}, "triggers")
check(re.search(r'cron: "\d+ \d+ \* \* [0-6]"', on), "the schedule is not weekly")
check(re.search(r"(?m)^permissions:\n  contents: read\n(?!  )", text), "permissions must be contents: read only")
check(text.count("permissions:") == 1, "job permissions are not expected")
check(re.search(r"(?m)^concurrency:\n  group: restore-check\n  cancel-in-progress: false\n", text), "concurrency")
check("if: github.ref == 'refs/heads/main' && vars.RESTORE_CHECK == 'true'\n" in text, "not gated off by default")
check("environment: restore-check\n" in text, "no protected environment")
check("timeout-minutes:" in text, "no timeout")
uses = re.findall(r"uses: (\S+)", text)
check(uses, "no actions")
for action in uses:
    check(re.search(r"@[0-9a-f]{40}$", action) and action in pinned, f"{action} is not pinned as in infra.yml")
check(text.count("persist-credentials: false") == text.count("actions/checkout@"), "credentials persisted")
check(re.findall(r"(?m)^\s*(?:- )?run: (.*)", text) == ["scripts/backup/restore-check.sh prod"], "only the script may run")
for banned in ("secrets.", "upload-artifact", "actions/cache", "GITHUB_STEP_SUMMARY", "continue-on-error", "pull_request"):
    check(banned not in text, banned)
EOF

echo "restore check: ok"
