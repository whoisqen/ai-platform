# Private prod values

Domains, addresses, networks and bucket names of `prod` stay out of this public repository. Argo CD reads them from a second, private repository over the public values. Secrets go into neither repository ([secrets.md](../secrets.md)).

The bucket name and endpoint of the backups are not values: they are keys of `Secret` `backup-s3` (S11).

## 1. Create the private repository

A person creates a private repository, `ai-platform-config`, with a protected `main` and this layout:

```text
ai-platform-config/
└── clusters/prod/
    ├── alertmanager.yaml
    ├── argocd.yaml
    ├── gateway.yaml
    ├── keycloak.yaml
    └── postgres.yaml
```

Start from the files of [clusters/prod/private-example/](../../clusters/prod/private-example/README.md) and replace every fake value. A missing file stops the sync of its application.

The issuer in `gateway.yaml` and `argocd.yaml` is the `hostname` of `keycloak.yaml` followed by `/realms/platform`.

## 2. Set the repository address

The applications name the placeholder `https://git.example.invalid/ai-platform-config.git`. The address is not a secret: replace it in this repository through a pull request. Use HTTPS on port 443 with a public address, as the network policy of `argocd-repo-server` allows nothing else.

```bash
url=https://github.com/<owner>/ai-platform-config.git
sed -i "s#https://git.example.invalid/ai-platform-config.git#$url#" clusters/prod/apps/*.yaml
make test-private-values
```

## 3. Read access for Argo CD

Create a token that can only read the contents of `ai-platform-config` (on GitHub: a fine-grained token for this one repository, `Contents: Read-only`). It is C2 in [secrets.md](../secrets.md): replace it every 90 days or after an incident.

Keep it in the root key store, not in OpenBao: Argo CD needs it before it deploys OpenBao, and nothing delivers an OpenBao value to namespace `argocd`.

After step 4.1, create the `repository` `Secret`. The token goes from the prompt through pipes: it is in no file, command argument, shell history or output.

```bash
set +x
read -rsp 'Token: ' token && echo
printf '%s' "$token" |
  kubectl -n argocd create secret generic ai-platform-config \
    --from-literal=type=git --from-literal=url="$url" --from-literal=username=x-access-token \
    --from-file=password=/dev/stdin --dry-run=client -o yaml |
  kubectl label --local -f - argocd.argoproj.io/secret-type=repository -o yaml |
  kubectl create -f -
unset token
```

`url` must be the address of step 2. To replace the token, run the same commands with `kubectl replace -f -` as the last one.

## 4. Bootstrap order

The applications are synced in [waves](../../platform/delivery/argocd/waves.md), and `gateway`, which reads the private repository, comes before `openbao`. So the address and the `Secret` must be in place before the root application, although `openbao` itself has no private values.

1. Install Argo CD. It has no `Application`, so its private values are passed with `-f` from a checkout of the private repository next to this one. Run the same command after each change of `argocd.yaml`.

   ```bash
   mise exec -- helm repo add argo https://argoproj.github.io/argo-helm
   mise exec -- helm dependency build platform/delivery/argocd
   mise exec -- helm upgrade --install argocd platform/delivery/argocd --namespace argocd --create-namespace \
     -f platform/delivery/argocd/values-prod.yaml -f ../ai-platform-config/clusters/prod/argocd.yaml
   ```

2. Create the `Secret` of step 3 and the other manual secrets of [secrets.md](../secrets.md).
3. Apply the root application: `kubectl apply -f clusters/prod/root.yaml`.
4. Check that no application reports a repository or values file error: `kubectl -n argocd get applications`.
