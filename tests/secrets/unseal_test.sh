#!/usr/bin/env bash
# Checks OpenBao unseal key, chart and manifests; AIP_CONTAINER=1 adds a throwaway container, AIP_LIVE=1 the live cluster
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/../.."
repo=$PWD

fail() {
  echo "FAIL: $*" >&2
  exit 1
}

chart=platform/security/openbao
keys=scripts/local/keys.sh
for file in "$chart"/{Chart.yaml,Chart.lock,values.yaml,values-local.yaml,network-policy.yaml,README.md} \
  "$chart"/templates/{network-policy,config,writer,example}.yaml "$keys"; do
  [[ -f "$file" ]] || fail "$file: missing"
done

mkdir -p .local
work="$(mktemp -d "$repo/.local/openbao-test.XXXXXX")"
suffix=${work##*.}
container=aip-openbao-test-$suffix
volume=aip-openbao-test-$suffix
cleanup() {
  if [[ -n ${started:-} ]]; then
    docker rm -f "$container" >/dev/null 2>&1 || true
    docker volume rm "$volume" >/dev/null 2>&1 || true
  fi
  rm -rf "${work:?}"
}
trap cleanup EXIT

# --- unseal key ---
key_dir=$work/.local/keys
path=$(AIP_KEYS_DIR=$key_dir "$keys" 2>"$work/keys.log") || fail "keys.sh failed: $(cat "$work/keys.log")"
[[ $path == "$key_dir/unseal.key" ]] || fail "keys.sh must print only the key path"
[[ $(stat -c '%s %a' "$path") == "32 600" ]] || fail "key must be 32 bytes with mode 600"
[[ $(stat -c %a "$key_dir") == 700 ]] || fail "key directory must have mode 700"
before=$(sha256sum "$path")
AIP_KEYS_DIR=$key_dir "$keys" >/dev/null 2>&1 || fail "second run of keys.sh failed"
[[ $(sha256sum "$path") == "$before" ]] || fail "keys.sh replaced an existing key"
git check-ignore -q .local/openbao/unseal.key || fail "the key location is not ignored by Git"
if AIP_KEYS_DIR=/nonexistent/plain "$keys" >/dev/null 2>"$work/plain.log"; then fail "keys.sh wrote a key outside .local"; fi
grep -q 'inside a .local directory' "$work/plain.log" || fail "keys.sh: unexpected refusal: $(cat "$work/plain.log")"
if AIP_KEYS_DIR=/nonexistent/.local/../escaped "$keys" >/dev/null 2>"$work/escaped.log"; then
  fail "keys.sh accepted a path that leaves .local"
fi
grep -q 'inside a .local directory' "$work/escaped.log" || fail "keys.sh: unexpected refusal: $(cat "$work/escaped.log")"
mkdir -p "$work/.local/short"
printf short >"$work/.local/short/unseal.key"
if AIP_KEYS_DIR=$work/.local/short "$keys" >/dev/null 2>&1; then fail "keys.sh accepted a truncated key"; fi

# The stub keeps the Secret in a file, so the apply path runs without a cluster.
mkdir -p "$work/bin" "$work/.local/cluster"
: >"$work/.local/cluster/kubeconfig"
cat >"$work/bin/kubectl" <<'STUB'
#!/usr/bin/env bash
set -euo pipefail
[[ -z ${STUB_FAIL:-} ]] || exit 1
case "$*" in
  *"get namespace"*) exit 0 ;;
  *"get secret"*) [[ ! -f $STUB_SECRET ]] || cat "$STUB_SECRET" ;;
  *"create secret"*)
    for arg in "$@"; do [[ $arg != --from-file=unseal.key=* ]] || base64 -w0 "${arg#*=*=}" >"$STUB_SECRET"; done ;;
  *) echo "unexpected kubectl call: $*" >&2; exit 1 ;;
esac
STUB
chmod +x "$work/bin/kubectl"
apply() {
  PATH="$work/bin:$PATH" STUB_SECRET=$work/secret AIP_KEYS_DIR=$key_dir AIP_DIR=$work/.local/cluster "$keys" apply
}
apply >"$work/apply.log" 2>&1 || fail "keys.sh apply failed: $(cat "$work/apply.log")"
[[ $(cat "$work/secret") == "$(base64 -w0 "$path")" ]] || fail "keys.sh apply stored another value"
apply >>"$work/apply.log" 2>&1 || fail "second keys.sh apply failed"
if grep -qF "$(base64 -w0 "$path")" "$work/apply.log"; then fail "keys.sh prints the key"; fi
printf other >"$work/secret"
if apply >/dev/null 2>&1; then fail "keys.sh apply ignored a different key in the cluster"; fi
[[ $(cat "$work/secret") == other ]] || fail "keys.sh apply replaced the key in the cluster"
if PROFILE=prod apply >/dev/null 2>&1; then fail "keys.sh apply accepted the prod profile"; fi
if key_dir=$work/.local/lost apply >"$work/lost.log" 2>&1; then fail "keys.sh apply made a new key for an existing Secret"; fi
[[ ! -e $work/.local/lost/unseal.key ]] || fail "keys.sh apply left a new key file behind: $(cat "$work/lost.log")"
if STUB_FAIL=1 key_dir=$work/.local/offline apply >/dev/null 2>&1; then fail "keys.sh apply ignored an unreachable cluster"; fi
[[ ! -e $work/.local/offline/unseal.key ]] || fail "keys.sh apply created a key without checking the cluster"

# --- chart ---
chart_version=0.30.9
chart_sha256=02663a5937d32ed7ac30d1979c7c33104a0d4802d6148cda9c7bdb8b187b6bf1
chart_url=https://github.com/openbao/openbao-helm/releases/download/openbao-$chart_version/openbao-$chart_version.tgz
image=quay.io/openbao/openbao:2.7.4@sha256:6e7c059d654591ae0bc342e9d86d7f8e8c63ecc3353d1b7ea9087da302969908
for file in Chart.yaml Chart.lock; do
  grep -Eq "^ *(- )?version: $chart_version\$" "$chart/$file" || fail "$file: chart version $chart_version expected"
done
kube="$(sed -n 's/^kubernetes_version=//p' scripts/local/up.sh)"

cp -R "$chart" "$work/chart"
rm -rf "$work/chart/charts"
mkdir "$work/chart/charts" "$work/docs"
curl -sSfL --retry 3 -o "$work/chart/charts/openbao-$chart_version.tgz" "$chart_url"
echo "$chart_sha256  $work/chart/charts/openbao-$chart_version.tgz" | sha256sum --check --quiet ||
  fail "the chart archive changed"

render() {
  helm template openbao "$work/chart" --namespace openbao --kube-version "$kube" --skip-tests "$@"
}
out=$work/rendered.yaml
render -f "$work/chart/values-local.yaml" >"$out" || fail "helm template failed"
# rejected <reason> <helm arguments>: rendering must fail with that reason
rejected() {
  local reason=$1
  shift
  if render "$@" >"$work/rejected.log" 2>&1; then fail "renders although $reason expected: $*"; fi
  grep -qF "$reason" "$work/rejected.log" || fail "$*: expected '$reason': $(cat "$work/rejected.log")"
}
printf 'seal:\n  config: seal "test" {}\n' >"$work/test-seal.yaml"
prod=(-f "$work/chart/values-prod.yaml")
rejected 'tls.enabled is required' -f "$work/test-seal.yaml"
rejected 'seal.config is required' "${prod[@]}" --set seal.config=
for flag in openbao.global.tlsDisable=true global.tlsDisable=true tls.enabled=false; do
  rejected 'must be the opposite' "${prod[@]}" --set "$flag"
done
rejected 'tls.enabled is required' "${prod[@]}" --set-string tls.enabled=false
rejected 'want boolean' "${prod[@]}" --set-string openbao.global.tlsDisable=false
[[ $(grep -lE 'tlsDisable: true|enabled: false$' "$chart"/values-*.yaml) == "$chart/values-local.yaml" ]] ||
  fail "only the local profile may turn TLS off"
grep -qE 'tls_disable *=|^ *listener ' "$chart/values.yaml" && fail "shared values must not configure the listener"

# prod: TLS from a referenced Secret
render "${prod[@]}" --set example.enabled=true >"$work/prod.yaml" || fail "prod does not render"
kubeconform -strict -ignore-missing-schemas -kubernetes-version "$kube" "$work/prod.yaml" || fail "prod: Kubernetes schemas"
for want in 'tls_cert_file = "/openbao/userconfig/openbao-tls/tls.crt"' 'tls_key_file = "/openbao/userconfig/openbao-tls/tls.key"' \
  'secretName: openbao-tls' 'value: "https://127.0.0.1:8200"' 'server: https://openbao.openbao.svc:8200' 'caProvider:' \
  'name: openbao-ca'; do
  grep -qF -- "$want" "$work/prod.yaml" || fail "prod: no $want"
done
if grep -E 'tls_disable|value: "?http://|server: http://|^kind: Secret$' "$work/prod.yaml"; then fail "prod: plain HTTP or a Secret"; fi
# prod has no KMS seal: the fallback is a key file from a Secret created outside Git.
for want in 'seal "static"' 'current_key_id = "prod-1"' 'current_key = "file:///openbao/unseal/unseal.key"' 'secretName: openbao-unseal'; do
  grep -qF -- "$want" "$work/prod.yaml" || fail "prod: no $want"
done
kubeconform -strict -kubernetes-version "$kube" "$out" || fail "Kubernetes schemas"

awk -v dir="$work/docs" '/^---/ { n++; next } { print > (dir "/" n+0) }' "$out"
docs() {
  grep -lxE "kind: ($1)" "$work"/docs/* || true
}
one() {
  local -a found
  mapfile -t found < <(docs "$1")
  ((${#found[@]} == 1)) || fail "expected one $1, found ${#found[@]}"
  echo "${found[0]}"
}

mapfile -t workloads < <(docs 'Deployment|DaemonSet|Job|CronJob|Pod')
((${#workloads[@]} == 0)) || fail "only the server StatefulSet is expected (injector must be off)"
server=$(one StatefulSet)
for want in '^  replicas: 1$' 'runAsNonRoot: true' 'readOnlyRootFilesystem: true' 'allowPrivilegeEscalation: false' \
  'type: RuntimeDefault' '- ALL$' '^ +requests:' '^ +limits:' 'secretName: openbao-unseal' \
  '-config=/openbao/extra' 'app.kubernetes.io/name: openbao' 'containerPort: 8200'; do
  grep -Eq -- "$want" "$server" || fail "StatefulSet: no $want"
done
if grep -Eq 'privileged: true|hostNetwork: true|hostPath:' "$server"; then fail "StatefulSet: access to the node"; fi
grep -qF "image: \"$image\"" "$server" || fail "StatefulSet: image without the pinned version and digest"

policy=policies/images/public-images.yaml
kyverno apply "$policy" --resource "$server" >"$work/allowed.log" 2>&1 || fail "image rejected: $(cat "$work/allowed.log")"
grep -Eq 'pass: 1, fail: 0, warn: 0, error: 0, skip: 0' "$work/allowed.log" ||
  fail "the image policy did not check the image: $(cat "$work/allowed.log")"

# The admission policies of the cluster accept the manifests and reject a literal secret in env.
for rules in policies/pods/*.yaml policies/secrets/*.yaml; do
  kyverno apply "$rules" --resource "$out" >"$work/admission.log" 2>&1 || fail "$rules: $(cat "$work/admission.log")"
  grep -Eq 'pass: [1-9][0-9]*, fail: 0, warn: 0, error: 0' "$work/admission.log" ||
    fail "$rules checked nothing: $(cat "$work/admission.log")"
done
sed 's/^\( *\)- name: HOST_IP$/\1- name: DB_PASSWORD\n\1  value: planted\n&/' "$server" >"$work/open-secret.yaml"
if kyverno apply policies/secrets/secrets-in-env.yaml --resource "$work/open-secret.yaml" >"$work/admission.log" 2>&1; then
  fail "a literal secret in env is admitted"
fi
grep -Eq 'fail: [1-9]' "$work/admission.log" || fail "rejection is not from the policy: $(cat "$work/admission.log")"

mapfile -t cluster_roles < <(docs ClusterRole)
((${#cluster_roles[@]} == 0)) || fail "own ClusterRole is not expected"
binding=$(one ClusterRoleBinding)
grep -qx '  name: system:auth-delegator' "$binding" || fail "only system:auth-delegator may be bound cluster-wide"

# The raft address is the pod's headless name, which must resolve before the pod is unsealed and Ready.
grep -A12 '^  name: openbao-internal$' "$out" | grep -x '  publishNotReadyAddresses: true' >/dev/null ||
  fail "openbao-internal must publish addresses of sealed pods"

netpol=$(one NetworkPolicy)
grep -q 'policyTypes: \[Ingress, Egress\]' "$netpol" || fail "network policy must restrict both directions"
[[ $(grep -oE 'port: [0-9]+' "$netpol" | sort -u | tr '\n' ' ') == "port: 53 port: 6443 port: 8200 " ]] ||
  fail "unexpected ports in the network policy"

# block <file> <key>: prints a literal block of a rendered ConfigMap
block() {
  awk -v key="$2" '$0 ~ "^  " key ": \\|" { on = 1; next } on && /^ ? ? ?[^ ]/ { on = 0 } on { sub(/^    /, ""); print }' "$1"
}
mapfile -t configmaps < <(docs ConfigMap)
for doc in "${configmaps[@]}"; do
  for key in extraconfig-from-values bootstrap seal listener; do
    content=$(block "$doc" "$key.hcl")
    [[ -z $content ]] || printf '%s\n' "$content" >"$work/$key.hcl"
  done
done
for key in extraconfig-from-values bootstrap seal listener; do
  [[ -s $work/$key.hcl ]] || fail "rendered config $key.hcl not found"
done
grep -q 'tls_disable = 1' "$work/listener.hcl" || fail "local must turn TLS off explicitly"
grep -qF 'value: "http://127.0.0.1:8200"' "$server" || fail "local: the CLI address must be http"
grep -q 'seal "static"' "$work/seal.hcl" || fail "no static seal for local"
grep -q 'current_key *= *"file:///openbao/unseal/unseal.key"' "$work/seal.hcl" || fail "the seal key must come from a file"
grep -q 'storage "raft"' "$work/extraconfig-from-values.hcl" || fail "raft storage expected"
for want in '^audit "file" "stdout"' 'path += "sys/mounts/secret"' 'path += "auth/kubernetes/role/external-secrets-postgres"' \
  'path += "auth/kubernetes/role/secrets-writer"' \
  'path += "auth/kubernetes/role/openbao-admin"' 'audience += "openbao"'; do
  grep -Eq -- "$want" "$work/bootstrap.hcl" || fail "bootstrap config: no $want"
done
# acl <policy>: prints the policy text from the self-init block
acl() {
  awk -v name="sys/policies/acl/$1\"" 'index($0, name) { on = 1 } on && /<<EOT/ { text = 1; next } text && /^ *EOT/ { exit } text' \
    "$work/bootstrap.hcl"
}
reader=$(acl external-secrets-postgres)
[[ $(grep -c '^ *path ' <<<"$reader") == 1 ]] || fail "the reader policy must have one path"
grep -q '^ *path "secret/data/postgres/\*"' <<<"$reader" || fail "the reader policy path"
grep -q 'capabilities = \["read"\]' <<<"$reader" || fail "the reader may only read"
writer=$(acl secrets-writer)
grep -q 'secret/data/postgres/\*' <<<"$writer" || fail "the writer policy path"
if [[ $(grep -A1 'secret/data/' <<<"$writer") =~ \"(read|delete|sudo)\" ]]; then fail "the writer must not read values"; fi
if grep -Eq 'path "(sys|auth|\*)|"sudo"' <<<"$reader$writer"; then fail "a policy reaches system paths"; fi

admin=$(acl openbao-admin)
[[ -n $admin ]] || fail "no admin policy"
if grep '^ *path ' <<<"$admin" | grep -vE '"(sys/policies/acl|auth/kubernetes/role)(/[a-z*-]+)?"'; then
  fail "the admin policy reaches more than policies and auth roles"
fi
grep -qx '  name: openbao-admin' "$work"/docs/* || fail "no ServiceAccount openbao-admin"

# --- one example secret ---
if grep -Eq '^kind: (SecretStore|ExternalSecret)$' "$out"; then fail "the example must be off by default"; fi
render -f "$work/chart/values-local.yaml" --set example.enabled=true --show-only templates/example.yaml >"$work/example.yaml"
for want in '^kind: SecretStore$' '^kind: ExternalSecret$' '^  refreshInterval: 1m$' 'namespace: postgres$' \
  'server: http://openbao.openbao.svc:8200$' 'role: external-secrets-postgres$' 'name: external-secrets-openbao$' \
  'audiences: \[openbao\]' 'key: postgres/example$'; do
  grep -Eq -- "$want" "$work/example.yaml" || fail "example: no $want"
done

# --- no plaintext secrets in manifests ---
plaintext() {
  local rc=0
  if grep -HnE 'PRIVATE KEY-----' "$@"; then rc=1; fi
  awk 'function flush() { if (at && (!request || data)) { print file ":" at ": kind: Secret"; bad = 1 } at = request = data = 0 }
    FNR == 1 { flush(); file = FILENAME }
    /^---/ { flush(); next }
    /^kind: *Secret *$/ { at = FNR }
    /^type: *kubernetes\.io\/service-account-token *$/ { request = 1 }
    /^["\047]?(data|stringData)["\047]? *:/ { data = 1 }
    END { flush(); exit bad }' "$@" || rc=1
  if grep -HniE "(^|[^a-z])(password|passwd|client_secret|api_?key|token|current_key)[\"']? *[:=] *[\"']?[^ \"'{\$#]" "$@" |
    grep -vE 'file://|[:=] *(true|false) *(#.*)?$'; then rc=1; fi
  awk 'FNR == 1 { name = "" }
    name != "" && /^ *value: *[^ ]/ && !/^ *value: *""/ { print FILENAME ":" FNR ": literal value of " name; bad = 1 }
    { name = "" }
    /^ *- name: *[A-Z0-9_]*(PASSWORD|PASSWD|SECRET|TOKEN|KEY|CREDENTIAL)/ { name = $NF }
    END { exit bad }' "$@" || rc=1
  return "$rc"
}
# Planted values are random and exist only in the temporary directory.
planted=$(head -c 12 /dev/urandom | od -An -tx1 | tr -d ' \n')
printf 'kind: Secret\n' >"$work/bad-1"
printf '    env:\n      - name: DB_PASSWORD\n        value: %s\n' "$planted" >"$work/bad-2"
printf 'data:\n  password: %s\n' "$planted" >"$work/bad-3"
printf 'token = "%s"\n' "$planted" >"$work/bad-4"
# A token request holds no value: Kubernetes fills it in; with data of its own it is a secret.
token_secret=$'apiVersion: v1\nkind: Secret\nmetadata:\n  name: a\ntype: kubernetes.io/service-account-token\n'
printf '%sdata:\n  other: %s\n' "$token_secret" "$planted" >"$work/bad-5"
printf '%sstringData: {other: %s}\n' "$token_secret" "$planted" >"$work/bad-6"
printf '%s---\nkind: Secret\n' "$token_secret" >"$work/bad-7"
printf '%s' "$token_secret" >"$work/good-1"
plaintext "$work/good-1" >/dev/null || fail "the detector rejects an empty service account token request"
for file in "$work"/bad-*; do
  if plaintext "$file" >/dev/null; then fail "the detector missed $(head -1 "$file")"; fi
done
mapfile -t manifests < <(git ls-files --cached --others --exclude-standard 'platform/*.yaml' 'clusters/*.yaml' |
  grep -v '^clusters/local/users')
plaintext "${manifests[@]}" "$out" "$work/example.yaml" || fail "plaintext secret in a manifest"
gitleaks dir --redact --no-banner --log-level error "$chart" || fail "gitleaks: $chart"
gitleaks dir --redact --no-banner --log-level error "$out" || fail "gitleaks: rendered manifests"

grep -qx '        key: postgres/example' platform/security/external-secrets/README.md ||
  fail "the External Secrets example reads a path the reader policy denies"
grep -qF 'make test-secrets' .github/workflows/checks.yml || fail "CI does not run make test-secrets"
grep -qF 'helm repo add openbao https://openbao.github.io/openbao-helm' "$chart/README.md" || fail "README: no helm repo add"
for want in external-secrets-postgres secrets-writer openbao-writer openbao-admin audit keys.sh; do
  grep -q "$want" "$chart/README.md" || fail "README does not describe $want"
done
echo "PASS: unseal key, chart and manifests"

# Prod consumers: stores, policies, roles, controllers and certificates.
python=python3
if ! "$python" -c 'import yaml' 2>/dev/null; then
  python3 -m venv "$work/venv"
  "$work/venv/bin/pip" install --quiet -r observability/alerts/tests/requirements.txt || fail "cannot install PyYAML"
  python=$work/venv/bin/python
fi
"$python" -B tests/gitops/secret_store_test.py || fail "secret store wiring of prod"

# --- throwaway container with the rendered configuration ---
if [[ ${AIP_CONTAINER:-} == 1 ]]; then
  run=$work/run
  mkdir -p "$run/config" "$run/extra" "$run/unseal" "$run/sa"
  cp "$work/extraconfig-from-values.hcl" "$run/config/"
  cp "$work/bootstrap.hcl" "$work/seal.hcl" "$work/listener.hcl" "$run/extra/"
  cp "$path" "$run/unseal/unseal.key"
  # Kubernetes auth is only configured here, so a self-signed CA and a dummy token are enough.
  openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=test -keyout "$work/ca.key" -out "$run/sa/ca.crt" 2>/dev/null
  echo dummy >"$run/sa/token"
  # Test-only logins with the real policies; nobody holds a root token after self-init.
  cat >"$run/extra/test-logins.hcl" <<'HCL'
initialize "test-logins" {
  request "enable" {
    operation = "update"
    path = "sys/auth/userpass"
    data = {
      type = "userpass"
    }
  }
  request "reader" {
    operation = "update"
    path = "auth/userpass/users/reader"
    data = {
      password = {
        eval_type = "string"
        eval_source = "env"
        env_var = "TEST_READER_LOGIN"
      }
      token_policies = ["external-secrets-postgres"]
    }
  }
  request "writer" {
    operation = "update"
    path = "auth/userpass/users/writer"
    data = {
      password = {
        eval_type = "string"
        eval_source = "env"
        env_var = "TEST_WRITER_LOGIN"
      }
      token_policies = ["secrets-writer"]
    }
  }
  request "admin" {
    operation = "update"
    path = "auth/userpass/users/admin"
    data = {
      password = {
        eval_type = "string"
        eval_source = "env"
        env_var = "TEST_ADMIN_LOGIN"
      }
      token_policies = ["openbao-admin"]
    }
  }
}
HCL
  # The container user is uid 100 with the host group, so mounted files stay private to them.
  chmod -R u=rwX,g=rX,o= "$run"
  chmod 711 "$work"
  random() { head -c 24 /dev/urandom | od -An -tx1 | tr -d ' \n'; }
  TEST_READER_LOGIN=$(random)
  TEST_WRITER_LOGIN=$(random)
  TEST_ADMIN_LOGIN=$(random)
  export TEST_READER_LOGIN TEST_WRITER_LOGIN TEST_ADMIN_LOGIN

  started=1
  docker volume create --label aip.test=openbao "$volume" >/dev/null
  docker run --rm --user 0 --network none -v "$volume:/openbao/data" --entrypoint chown "$image" "100:$(id -g)" /openbao/data
  docker run -d --name "$container" --label aip.test=openbao --network none --memory 512m \
    --add-host openbao-0.openbao-internal:127.0.0.1 --user "100:$(id -g)" \
    --read-only --cap-drop ALL --security-opt no-new-privileges --tmpfs /tmp \
    -e BAO_ADDR=http://127.0.0.1:8200 -e BAO_API_ADDR=http://127.0.0.1:8200 -e BAO_CLUSTER_ADDR=https://openbao-0.openbao-internal:8201 \
    -e SKIP_CHOWN=true -e SKIP_SETCAP=true -e TEST_READER_LOGIN -e TEST_WRITER_LOGIN -e TEST_ADMIN_LOGIN \
    -v "$volume:/openbao/data" -v "$run/config:/openbao/config:ro" -v "$run/extra:/openbao/extra:ro" \
    -v "$run/unseal:/openbao/unseal:ro" -v "$run/sa:/var/run/secrets/kubernetes.io/serviceaccount:ro" \
    "$image" bao server -config=/openbao/config -config=/openbao/extra >/dev/null

  bao() { docker exec -i -e BAO_TOKEN "$container" bao "$@"; }
  wait_unsealed() {
    local deadline=$((SECONDS + 120))
    until bao status >/dev/null 2>&1; do
      ((SECONDS < deadline)) || fail "not unsealed within 120 s: $(docker logs "$container" 2>&1 | grep -E 'ERROR|error' | tail -5)"
      sleep 1
    done
  }
  login() { # user password
    local deadline=$((SECONDS + 60)) token
    until token=$(printf '%s' "$2" | bao write -field=token "auth/userpass/login/$1" password=- 2>/dev/null); do
      ((SECONDS < deadline)) || fail "login of $1 failed: $(docker logs "$container" 2>&1 | grep -E 'ERROR|error' | tail -5)"
      sleep 1
    done
    printf '%s' "$token"
  }
  as() { # token command...
    local token=$1
    shift
    BAO_TOKEN=$token bao "$@"
  }
  denied() { # token description command...
    local token=$1 what=$2
    shift 2
    if as "$token" "$@" >"$work/denied.log" 2>&1; then fail "$what is allowed"; fi
    grep -q 'permission denied' "$work/denied.log" || fail "$what: unexpected error: $(cat "$work/denied.log")"
  }

  wait_unsealed
  writer_token=$(login writer "$TEST_WRITER_LOGIN")
  first=$(random)
  second=$(random)
  printf '%s' "$first" | as "$writer_token" kv put -mount=secret postgres/example password=- >/dev/null ||
    fail "the writer cannot create a secret"
  reader_token=$(login reader "$TEST_READER_LOGIN")
  read_value() { as "$reader_token" kv get -mount=secret -field=password postgres/example; }
  [[ $(read_value) == "$first" ]] || fail "the reader does not get the value"
  printf '%s' "$second" | as "$writer_token" kv put -mount=secret postgres/example password=- >/dev/null ||
    fail "the writer cannot update a secret"
  [[ $(read_value) == "$second" ]] || fail "the updated value is not returned"
  denied "$writer_token" "reading a value by the writer" kv get -mount=secret postgres/example
  denied "$reader_token" "writing by the reader" kv put -mount=secret postgres/example password=x
  denied "$reader_token" "reading another namespace" kv get -mount=secret keycloak/example
  denied "$reader_token" "listing secrets by the reader" kv metadata get -mount=secret postgres/example
  denied "$writer_token" "changing policies by the writer" policy write secrets-writer /dev/null
  echo "PASS: self-init, policies and secret update"

  admin_token=$(login admin "$TEST_ADMIN_LOGIN")
  rule='path "secret/metadata/app/*" { capabilities = ["list"] }'
  printf '%s' "$rule" | as "$admin_token" policy write app-test - >/dev/null || fail "the admin cannot write a policy"
  as "$admin_token" write auth/kubernetes/role/app-test bound_service_account_names=app \
    bound_service_account_namespaces=app audience=openbao token_policies=app-test >/dev/null ||
    fail "the admin cannot write an auth role"
  as "$admin_token" read auth/kubernetes/role/external-secrets-postgres >/dev/null || fail "the admin cannot read a role"
  denied "$admin_token" "reading a value by the admin" read secret/data/postgres/example
  denied "$admin_token" "listing secrets by the admin" list secret/metadata/postgres
  denied "$admin_token" "writing a value by the admin" write secret/data/postgres/example - <<<'{"data":{"a":"b"}}'
  denied "$admin_token" "mounting by the admin" secrets enable -path=other kv
  denied "$admin_token" "enabling auth by the admin" auth enable approle
  denied "$admin_token" "disabling audit by the admin" delete sys/audit/stdout
  denied "$admin_token" "creating tokens by the admin" token create -policy=external-secrets-postgres
  for name in openbao-admin OpenBao-Admin default; do
    denied "$admin_token" "changing policy $name by the admin" write "sys/policies/acl/$name" policy="$rule"
  done
  denied "$admin_token" "deleting its policy by the admin" delete sys/policies/acl/openbao-admin
  for name in openbao-admin OpenBao-Admin; do
    denied "$admin_token" "changing role $name by the admin" write "auth/kubernetes/role/$name" token_policies=app-test
  done
  echo "PASS: the admin manages policies and roles only"

  docker restart "$container" >/dev/null
  wait_unsealed
  reader_token=$(login reader "$TEST_READER_LOGIN")
  [[ $(read_value) == "$second" ]] || fail "the value is lost after restart"
  echo "PASS: unsealed after restart without a person"

  docker logs "$container" >"$work/server.log" 2>&1
  grep -q '"path":"secret/data/postgres/example"' "$work/server.log" || fail "no audit record of the secret access"
  for value in "$first" "$second" "$reader_token" "$writer_token" "$TEST_READER_LOGIN"; do
    if grep -qF "$value" "$work/server.log"; then fail "a plaintext secret is in the log"; fi
  done
  echo "PASS: audit log without plaintext values"

  # The prod listener with a throwaway certificate; the data and the seal stay local.
  docker rm -f "$container" >/dev/null
  mkdir -p "$run/tls"
  openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=openbao -addext subjectAltName=IP:127.0.0.1 \
    -keyout "$run/tls/tls.key" -out "$run/tls/tls.crt" 2>/dev/null
  block "$work/prod.yaml" listener.hcl >"$run/extra/listener.hcl"
  chmod -R u=rwX,g=rX,o= "$run"
  docker run -d --name "$container" --label aip.test=openbao --network none --memory 512m \
    --add-host openbao-0.openbao-internal:127.0.0.1 --user "100:$(id -g)" \
    --read-only --cap-drop ALL --security-opt no-new-privileges --tmpfs /tmp \
    -e BAO_ADDR=https://127.0.0.1:8200 -e BAO_CACERT=/openbao/userconfig/openbao-tls/tls.crt \
    -e BAO_API_ADDR=https://127.0.0.1:8200 -e BAO_CLUSTER_ADDR=https://openbao-0.openbao-internal:8201 \
    -e SKIP_CHOWN=true -e SKIP_SETCAP=true -e TEST_READER_LOGIN -e TEST_WRITER_LOGIN -e TEST_ADMIN_LOGIN \
    -v "$volume:/openbao/data" -v "$run/config:/openbao/config:ro" -v "$run/extra:/openbao/extra:ro" \
    -v "$run/unseal:/openbao/unseal:ro" -v "$run/sa:/var/run/secrets/kubernetes.io/serviceaccount:ro" \
    -v "$run/tls:/openbao/userconfig/openbao-tls:ro" \
    "$image" bao server -config=/openbao/config -config=/openbao/extra >/dev/null
  wait_unsealed
  if docker exec -e BAO_ADDR=http://127.0.0.1:8200 "$container" bao status >/dev/null 2>&1; then
    fail "the TLS listener answers plain HTTP"
  fi
  echo "PASS: TLS listener"

  # Self-init of prod with its consumers, on an empty volume and the local listener.
  docker rm -f "$container" >/dev/null
  docker volume rm "$volume" >/dev/null
  docker volume create --label aip.test=openbao "$volume" >/dev/null
  docker run --rm --user 0 --network none -v "$volume:/openbao/data" --entrypoint chown "$image" "100:$(id -g)" /openbao/data
  chmod -R u=rwX "$run/extra"
  block "$work/prod.yaml" bootstrap.hcl >"$run/extra/bootstrap.hcl"
  cp "$work/listener.hcl" "$run/extra/listener.hcl"
  sed -i 's/"external-secrets-postgres"\]$/"external-secrets-keycloak"]/' "$run/extra/test-logins.hcl"
  chmod -R u=rwX,g=rX,o= "$run"
  docker run -d --name "$container" --label aip.test=openbao --network none --memory 512m \
    --add-host openbao-0.openbao-internal:127.0.0.1 --user "100:$(id -g)" \
    --read-only --cap-drop ALL --security-opt no-new-privileges --tmpfs /tmp \
    -e BAO_ADDR=http://127.0.0.1:8200 -e BAO_API_ADDR=http://127.0.0.1:8200 -e BAO_CLUSTER_ADDR=https://openbao-0.openbao-internal:8201 \
    -e SKIP_CHOWN=true -e SKIP_SETCAP=true -e TEST_READER_LOGIN -e TEST_WRITER_LOGIN -e TEST_ADMIN_LOGIN \
    -v "$volume:/openbao/data" -v "$run/config:/openbao/config:ro" -v "$run/extra:/openbao/extra:ro" \
    -v "$run/unseal:/openbao/unseal:ro" -v "$run/sa:/var/run/secrets/kubernetes.io/serviceaccount:ro" \
    "$image" bao server -config=/openbao/config -config=/openbao/extra >/dev/null
  wait_unsealed
  writer_token=$(login writer "$TEST_WRITER_LOGIN")
  for secret in keycloak/keycloak-admin postgres/keycloak-db postgres/backup-s3; do
    printf '%s' "$(random)" | as "$writer_token" kv put -mount=secret "$secret" password=- >/dev/null ||
      fail "the writer cannot create $secret"
  done
  reader_token=$(login reader "$TEST_READER_LOGIN")
  for secret in keycloak/keycloak-admin postgres/keycloak-db; do
    as "$reader_token" kv get -mount=secret "$secret" >/dev/null || fail "keycloak cannot read $secret"
  done
  denied "$reader_token" "reading the backup key by keycloak" kv get -mount=secret postgres/backup-s3
  denied "$writer_token" "reading a consumer value by the writer" kv get -mount=secret keycloak/keycloak-admin
  admin_token=$(login admin "$TEST_ADMIN_LOGIN")
  for namespace in argocd backup datadog keycloak langfuse librechat model-release model-tests monitoring neo4j night-shift qdrant; do
    as "$admin_token" read "auth/kubernetes/role/external-secrets-$namespace" >/dev/null || fail "no role of $namespace"
    as "$admin_token" read "sys/policies/acl/external-secrets-$namespace" >/dev/null || fail "no policy of $namespace"
  done
  echo "PASS: consumer policies and roles of prod"
fi

# --- live cluster: needs installed OpenBao, External Secrets and the example ---
if [[ ${AIP_LIVE:-} == 1 ]]; then
  dir=${AIP_DIR:-$repo/.local/${AIP_CLUSTER:-ai-platform-local}}
  k() { kubectl --kubeconfig "$dir/kubeconfig" "$@"; }
  k -n openbao delete pod openbao-0 --wait >/dev/null
  until k -n openbao get pod openbao-0 >/dev/null 2>&1; do sleep 1; done
  k -n openbao wait --for=condition=Ready pod/openbao-0 --timeout=120s >/dev/null || fail "not unsealed within 120 s"
  value=$(head -c 24 /dev/urandom | od -An -tx1 | tr -d ' \n')
  token=$(k -n openbao create token openbao-writer --audience openbao --duration 10m |
    k -n openbao exec -i openbao-0 -- bao write -field=token auth/kubernetes/login role=secrets-writer jwt=-)
  printf '%s\n%s' "$token" "$value" | k -n openbao exec -i openbao-0 -- \
    sh -c 'read -r BAO_TOKEN; export BAO_TOKEN; bao kv put -mount=secret postgres/example password=-' >/dev/null
  expected=$(printf '%s' "$value" | base64 -w0)
  deadline=$((SECONDS + 300))
  until [[ $(k -n postgres get secret example -o 'jsonpath={.data.password}' 2>/dev/null) == "$expected" ]]; do
    ((SECONDS < deadline)) || fail "the new value did not reach the Secret within 5 minutes"
    sleep 5
  done
  echo "PASS: live cluster"
fi
