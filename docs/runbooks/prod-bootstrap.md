# First installation of prod

From an empty Talos cluster to Argo CD syncing the platform (002, T008). The order matters: every step needs the ones before it. Addresses and host names here are invented.

## Before you start

- The `cluster` state is applied, etcd is bootstrapped and `kubeconfig` is written, as in [Prod nodes](../../talos/prod/README.md). Nodes stay `NotReady` until Cilium runs.
- You are on the VPN; the nodes have private addresses only.
- The shared filesystem is mounted on every node: `talosctl get volumestatus x-weights` shows `ready`.
- `values-prod.yaml` files name `example.test` hosts. The source Argo CD reads must name the real ones.
- Tools of `mise.toml` and `curl`; run every command from the repository root.

```bash
export KUBECONFIG=.local/talos/prod/kubeconfig
kubectl get nodes
```

## 1. Gateway API CRDs

Cilium disables its gateway controller when the CRDs are missing.

```bash
crds=$(mktemp -d)
while read -r sum url; do
  curl -fsSL "$url" -o "$crds/${url##*/}"
  echo "$sum  $crds/${url##*/}" | sha256sum --check --quiet || exit 1
done <platform/network/cilium/files/gateway-api.sha256
kubectl apply --server-side -f "$crds"
rm -r "$crds"
```

## 2. Cilium

No Application manages Cilium: run the same command to upgrade it.

```bash
helm dependency build platform/network/cilium
helm upgrade --install cilium platform/network/cilium --namespace kube-system \
  -f platform/network/cilium/values.yaml -f platform/network/cilium/values-prod.yaml --wait --timeout 15m
kubectl wait --for=condition=Ready nodes --all --timeout 10m
```

## 3. Secrets that cannot come from OpenBao

The unseal key of OpenBao: create it as described in [OpenBao, Unseal](../../platform/security/openbao/README.md#unseal) and keep the copy outside the cloud.

```bash
kubectl create namespace openbao
(umask 077 && head -c 32 /dev/urandom >unseal.key)
kubectl -n openbao create secret generic openbao-unseal --from-file=unseal.key
# Move unseal.key to the root key store, then delete the file.
```

The API token of the DNS provider that the certificate issuer uses, limited to editing the records of the platform zone ([ingress](../../platform/network/ingress/README.md)):

```bash
kubectl create namespace ingress
read -rs token
printf '%s' "$token" | kubectl -n ingress create secret generic acme-dns-token --from-file=token=/dev/stdin
unset token
```

## 4. Namespaces behind the gateway

The gateway accepts routes only from labelled namespaces.

```bash
for namespace in keycloak monitoring; do
  kubectl create namespace "$namespace"
  kubectl label namespace "$namespace" ai-platform/gateway-access=true
done
```

## 5. Argo CD

```bash
helm dependency build platform/delivery/argocd
helm upgrade --install argocd platform/delivery/argocd --namespace argocd --create-namespace \
  -f platform/delivery/argocd/values.yaml -f platform/delivery/argocd/values-prod.yaml --wait --timeout 15m
```

## 6. The platform

```bash
kubectl apply -f clusters/prod/root.yaml
kubectl -n argocd get applications --watch
```

Services that need a Secret wait until its value is in OpenBao.

## 7. Values in OpenBao

When the `openbao` application is healthy, enter the values listed in [secrets.md](../secrets.md) with the writer account ([OpenBao](../../platform/security/openbao/README.md)).

## 8. Names

Point the gateway names (`sso.example.test`, `grafana.example.test`) at the private addresses of the system nodes, one `A` record per node, in the DNS the VPN clients use. The certificate is validated through the public zone of the DNS provider of step 3.

## Check

```bash
kubectl -n ingress get certificate,gateway
curl -fsS https://sso.example.test/realms/platform/.well-known/openid-configuration
```

The certificate is `Ready`, the gateway is `Programmed`, and the address answers without `--insecure` once the `platform` realm exists ([Keycloak module](../../infra/modules/keycloak/README.md)).
