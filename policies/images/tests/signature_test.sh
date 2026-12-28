#!/usr/bin/env bash
# Перевіряє підпис копією own-images.yaml на сторонніх публічних образах; потрібна мережа, кластер і Docker не потрібні.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."
policy=own-images.yaml

fail() {
  echo "FAIL: $*" >&2
  exit 1
}

command -v kyverno >/dev/null || fail "немає програми kyverno"
[[ -f $policy ]] || fail "немає політики $policy"

repository=whoisqen/ai-platform
# Ті самі значення, що в tests/images/verify_test.sh.
ours_subject="https://github.com/$repository/.github/workflows/image.yml@refs/heads/main"
for line in \
  "subject: $ours_subject" \
  "issuer: https://token.actions.githubusercontent.com" \
  "githubWorkflowRepository: $repository" \
  "githubWorkflowRef: refs/heads/main" \
  "glob: ghcr.io/$repository/*"; do
  grep -qF -- "$line" "$policy" || fail "у $policy немає рядка: $line"
done

# Образ trivy 0.77.0: keyless-підпис із reusable workflow у форматі bundle, як у cosign 3.
signed_repo=aquasecurity/trivy
signed="ghcr.io/$signed_repo@sha256:6c905f47039ccead7e05e9c452b9a880e02d5a410d7eb6b70fa71fd9f7f54a36"
signed_subject="https://github.com/$signed_repo/.github/workflows/reusable-release.yaml@refs/tags/v0.77.0"
# Образ без підпису Cosign.
unsigned="ghcr.io/ggml-org/llama.cpp@sha256:e3f7294ef852457f7eaebcd34bf021e26a5d3433d5f8f01183787debd3e109ca"

mkdir -p ../../.local
work="$(mktemp -d "$PWD/../../.local/signature-test.XXXXXX")"
trap 'rm -rf "$work"' EXIT
# Порожні облікові дані: образи читаються анонімно.
export DOCKER_CONFIG="$work"

# run <назва> <образ> <pass|fail> <очікуваний текст> [вирази sed для копії політики]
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
    fail "$name: очікувалося $want (код $status)"
  fi
  echo "PASS: $name"
}

trust_subject="s#subject: $ours_subject#subject: $signed_subject#"
trust_repo="s#githubWorkflowRepository: $repository#githubWorkflowRepository: $signed_repo#"
trust_ref="s#githubWorkflowRef: refs/heads/main#githubWorkflowRef: refs/tags/v0.77.0#"

run "контроль: довірений підпис проходить" "$signed" pass "pass: 1" \
  -e "$trust_subject" -e "$trust_repo" -e "$trust_ref"
run "образ без підпису" "$unsigned" fail "no matching" -e "s#^\$##"
run "підпис іншого репозиторію й пайплайна" "$signed" fail "no matching CertificateIdentity" -e "s#^\$##"
run "наш пайплайн, викликаний чужим репозиторієм" "$signed" fail "expected GithubWorkflowRepository" \
  -e "$trust_subject" -e "$trust_ref"
run "наш репозиторій, інша гілка" "$signed" fail "expected GithubWorkflowRef" \
  -e "$trust_subject" -e "$trust_repo"
