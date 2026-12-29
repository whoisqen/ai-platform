#!/usr/bin/env bash
# Checks signatures with a copy of own-images.yaml on third-party public images; needs network, no cluster or Docker.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."
policy=own-images.yaml

fail() {
  echo "FAIL: $*" >&2
  exit 1
}

command -v kyverno >/dev/null || fail "kyverno is not installed"
[[ -f $policy ]] || fail "policy not found: $policy"

repository=whoisqen/ai-platform
# Same values as in tests/images/verify_test.sh.
ours_subject="https://github.com/$repository/.github/workflows/image.yml@refs/heads/main"
for line in \
  "subject: $ours_subject" \
  "issuer: https://token.actions.githubusercontent.com" \
  "githubWorkflowRepository: $repository" \
  "githubWorkflowRef: refs/heads/main" \
  "glob: ghcr.io/$repository/*"; do
  grep -qF -- "$line" "$policy" || fail "$policy lacks the line: $line"
done

# trivy 0.77.0 image: keyless signature from a reusable workflow in bundle format, as with cosign 3.
signed_repo=aquasecurity/trivy
signed="ghcr.io/$signed_repo@sha256:6c905f47039ccead7e05e9c452b9a880e02d5a410d7eb6b70fa71fd9f7f54a36"
signed_subject="https://github.com/$signed_repo/.github/workflows/reusable-release.yaml@refs/tags/v0.77.0"
# Image without a Cosign signature.
unsigned="ghcr.io/ggml-org/llama.cpp@sha256:e3f7294ef852457f7eaebcd34bf021e26a5d3433d5f8f01183787debd3e109ca"

mkdir -p ../../.local
work="$(mktemp -d "$PWD/../../.local/signature-test.XXXXXX")"
trap 'rm -rf "$work"' EXIT
# Empty credentials: images are read anonymously.
export DOCKER_CONFIG="$work"

# run <name> <image> <pass|fail> <expected text> [sed expressions for the policy copy]
run() {
  local name="$1" image="$2" want="$3" text="$4" output status=0
  shift 4
  sed -e "s#glob: ghcr.io/$repository/\*#glob: ${image%@*}*#" "$@" "$policy" >"$work/policy.yaml"
  printf 'apiVersion: v1\nkind: Pod\nmetadata:\n  name: probe\nspec:\n  containers:\n    - name: app\n      image: %s\n' \
    "$image" >"$work/pod.yaml"
  output="$(kyverno apply "$work/policy.yaml" --resource "$work/pod.yaml" --registry 2>&1)" || status=$?
  local summary="pass: 1, fail: 0, warn: 0, error: 0"
  [[ $want == pass ]] || summary="pass: 0, fail: 1, warn: 0, error: 0"
  if ! grep -qF -- "$summary" <<<"$output" || ! grep -qF -- "$text" <<<"$output"; then
    echo "$output" >&2
    fail "$name: expected $want (exit code $status)"
  fi
  echo "PASS: $name"
}

trust_subject="s#subject: $ours_subject#subject: $signed_subject#"
trust_repo="s#githubWorkflowRepository: $repository#githubWorkflowRepository: $signed_repo#"
trust_ref="s#githubWorkflowRef: refs/heads/main#githubWorkflowRef: refs/tags/v0.77.0#"

run "control: a trusted signature passes" "$signed" pass "pass: 1" \
  -e "$trust_subject" -e "$trust_repo" -e "$trust_ref"
run "unsigned image" "$unsigned" fail "no signatures found"
run "signature of another repository and pipeline" "$signed" fail "no matching CertificateIdentity"
run "our pipeline called by a foreign repository" "$signed" fail "expected GithubWorkflowRepository" \
  -e "$trust_subject" -e "$trust_ref"
run "our repository, another branch" "$signed" fail "expected GithubWorkflowRef" \
  -e "$trust_subject" -e "$trust_repo"
