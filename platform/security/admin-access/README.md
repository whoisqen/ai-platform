# Administrator rights for one hour

A `platform-admins` member asks for a token of the account `platform-admin` that lives one hour at most, and works with that token (003, T024; S4 in [secrets.md](../../../docs/secrets.md)). No own code and no controller: the API server issues the token, expires it and records its use.

```bash
TOKEN=$(kubectl -n admin-access create token platform-admin --duration=1h)
kubectl --token="$TOKEN" -n <namespace> delete pod <pod>
```

`kubectl` sends a client certificate of the kubeconfig together with `--token`, and the certificate wins. Use a kubeconfig without a certificate, or check with `kubectl auth whoami`.

## Rights

Read workloads, nodes and logs; delete and evict pods, scale Deployments and StatefulSets, patch nodes (cordon). Not allowed: Secrets, exec, port forwarding, changing workload templates, RBAC, impersonation and tokens of other accounts, because each of them could outlast the hour. Everything else goes through Git; an emergency beyond this uses the certificates of [admin access](../../../docs/runbooks/admin-access.md).

`admission.yaml` refuses a longer token, any pod in `admin-access` and a permanent token Secret.

## Record

The token request names the person, and every later request names `system:serviceaccount:admin-access:platform-admin`. Talos 1.14.9 writes a `Metadata` audit log of the API server by default; it stays on the node, nothing collects it, and it does not say which of two concurrent token holders acted.

## Depends on

- The API server accepting Keycloak tokens with group prefix `oidc:`. This is not configured in `talos/`, so today only the holder of the administrator certificate can ask for the token.
- No Application applies this directory yet.

## Verification

`make test-admin-rights` checks the manifests without a cluster. On 2026-12-30 they were also applied to a local `kube-apiserver` 1.37.0 without nodes, with static tokens in place of Keycloak: a one-hour token was issued; a two-hour token, another group, Secrets, exec, RBAC, a pod and a token Secret were refused. Not run on Talos.
