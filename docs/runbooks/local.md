# Common errors of the local run

Commands are run from the repository root. The headings below contain part of the message that the script prints.

## First

```bash
make doctor
```

`make doctor` checks the tools, Docker, free memory and disk, and names each problem with a `FAIL:` line. `make local` runs this check itself.

`PROFILE` sets the profile (`local`, `local-lite`, `ci`). The removal commands are run with the same `PROFILE` as the creation:

```bash
make local-down PROFILE=ci
```

The `local` and `local-lite` clusters are called `ai-platform-local`, the `ci` cluster is called `ai-platform-ci`. State and keys are in `.local/<cluster name>/`.

A repeated `make local` continues an interrupted run and does not recreate the nodes if all of them exist.

A cluster created before the ingress gateway appeared has to be recreated, because the port and the registry mirror are set only when the nodes are created (caches are kept):

```bash
make local-down
make local
```

## Gateway, local Git and registry

- `local` and `local-lite` publish the gateway port on `127.0.0.1:8443`, and pods resolve `*.localhost` through CoreDNS. The `ci` profile gets the Gateway API CRDs and controller: no port, no listener on the node network and no DNS rule.
- `make local` installs Argo CD and applies `clusters/local/root.yaml`; the gateway and certificates are then deployed by Argo CD from [platform/network/ingress](../../platform/network/ingress/README.md).
- The Git repository has a fixed address in the cluster network, and Argo CD only reads from it. `make local` pushes the current commit there as the `main` branch; uncommitted changes are not deployed.
- The image registry is also outside the cluster: nodes read it at `scripts/local/registry.sh address`, and the computer pushes to it at `scripts/local/registry.sh push-address`.
- Backups go to SeaweedFS, also outside the cluster: pods reach it at `scripts/local/s3.sh address`, the computer at `scripts/local/s3.sh endpoint`, bucket `backups`. `make local-down` keeps its volume and keys, `make local-purge` removes them. Retention follows `infra/modules/storage/retention.tf`; an expiry pass runs every hour (`AIP_S3_EXPIRY_INTERVAL`, seconds, read when the container is created).
- The `ci` profile starts none of the local Git, registry and S3.

## Demo

```bash
make demo
```

The target runs `make local`, then `scripts/local/demo.sh`. The script first shows chat, permissions and masking with the `search`, `calc` and `audit` relay programs started on this computer, with a throwaway token issuer, a stand-in for the search index and the demo documents. No model answers in this part: it prints the tool calls of each assistant. It does not test the chat, Keycloak, Qdrant or the indexer, which are not connected to each other in the cluster yet. Without a cluster: `scripts/local/demo.sh offline` (needs Go, Python and openssl), checked by `make test-demo-chat`.

Then it runs `tests/e2e/demo_test.sh`: applications are `Synced` and `Healthy`, a manual change is reverted, `local-simulator` and `local-chat` answer over HTTPS through the gateway, simulator replicas go 1→N→1 under load, and the `model.waiting` alert fires and closes. To check again without starting a cluster: `make test-demo`.

When port 8443 is busy and free memory is below the `make doctor` threshold:

```bash
AIP_GATEWAY_PORT=18443 AIP_MIN_MEMORY_GB=8 make demo
```

Delete the cluster with `make local-down` (image caches are kept), or together with the caches with `make local-purge`.

## Initial passwords

`make local` waits for OpenBao, generates the passwords under `secret/local/` and lists the test accounts. A password is printed only on request: `mise exec -- scripts/local/bootstrap-secrets.sh password <user>`.

### `OpenBao is not ready after`

Check the `openbao` application and pod (`kubectl -n openbao get pods`), then run `make local` again. `AIP_SECRETS_TIMEOUT` sets the wait in seconds.

### `cannot log in to OpenBao`

The store was initialized before the role `local-accounts` existed. Recreate its storage as [platform/security/openbao](../../platform/security/openbao/README.md) describes, or recreate the cluster.

### `port-forward to Keycloak stopped` or `tofu apply failed`

`make local` applies the realm only when Keycloak is installed. Check `kubectl -n keycloak get pods`, then run `make local` again. Port `8080` is changed with `AIP_KEYCLOAK_PORT`.

## Tools

### `is not installed`

Install the named program. Docker, make, and mise are installed by hand; mise installs the other tools:

```bash
mise install
```

If mise refuses to read `mise.toml` as untrusted, review the file and run `mise trust`.

### `mise.toml needs`

The tool version is not the one in `mise.toml`. Run `mise install` and run through `make`, which calls `mise exec` itself.

## Resources

### `Docker daemon does not answer` or `Docker is not running`

Start Docker and check that `docker info` works without `sudo`.

### `not enough memory`

Close heavy programs and check `free -h`. The threshold includes a margin for the next stages; measurements are in [local-resources.md](../local-resources.md). The threshold can be changed at your own risk:

```bash
AIP_MIN_MEMORY_GB=8 make local
```

### `not enough disk`

Check the disk that holds the Docker data:

```bash
docker info --format '{{.DockerRootDir}}'
docker system df
```

`make local-purge` removes the caches of this project (together with the `local` cluster; the next run downloads everything again). Do not delete other people's images, containers and volumes at random. `AIP_MIN_DISK_GB` changes the threshold.

If space ran out while images were already being downloaded, free the disk and repeat `make local`.

## Network

### `no DNS server answers`

The nodes get no answer from the computer's DNS servers. Set working addresses:

```bash
AIP_DNS="<address> <address>" make local
```

### `cannot create network`

The `10.5.0.0/24` subnet is already taken by another Docker network. Most often it is the cluster of another profile, because all profiles use the same subnet. Delete it with its own profile:

```bash
make local-down PROFILE=ci
make local-down
```

An interrupted `make test-cluster` leaves the `ai-platform-test` cluster:

```bash
AIP_CLUSTER=ai-platform-test make local-down
```

Do not delete a network that does not belong to the project without its owner's consent (`docker network ls`).

### `has no gateway port`

The nodes were created without the gateway port. Recreate the cluster:

```bash
make local-down
make local
```

### `is busy, free it or set AIP_GATEWAY_PORT`

Port `127.0.0.1:8443` is taken by another program (`ss -ltnp`). Free it or, if the program must not be stopped, set another host port:

```bash
AIP_GATEWAY_PORT=18443 make local
```

`*.localhost:8443` addresses then do not work from the computer: the address for the browser and for pods no longer matches, so this is for checks only. A request to the gateway with the right name and Host:

```bash
curl --cacert .local/local-ca.crt --connect-to keycloak.localhost:8443:127.0.0.1:18443 https://keycloak.localhost:8443/
```

### `exists with other settings`

A network with the cluster name already exists, but with a different subnet or label. Check it:

```bash
docker network inspect ai-platform-local
```

If it belongs to the project, delete it together with the cluster using the same `PROFILE` and repeat `make local`:

```bash
make local-down
make local
```

### `is unreachable`

The chart repository is unavailable. A chart already downloaded is in `.local/cache/`, so a repeated run works with it. The first run needs the network.

The registry caches hold only what has already been downloaded. So the first run needs access to docker.io, ghcr.io, quay.io and registry.k8s.io.

## Cluster creation

### `talosctl cluster create failed`

The script prints the end of the log. The full log:

```bash
less .local/ai-platform-local/create.log
docker ps -a --filter label=talos.cluster.name=ai-platform-local
```

`make local-down` deletes this log together with the cluster, so read it first.

### `Kubernetes API is not ready after 15 minutes` or `not all nodes registered`

Check the nodes and their logs, then repeat `make local`:

```bash
docker ps -a --filter label=talos.cluster.name=ai-platform-local
docker logs --tail 50 ai-platform-local-controlplane-1
```

If the repeated run fails the same way, create the cluster again (caches are kept):

```bash
make local-down
make local
```

Pod status once the API is responding:

```bash
KUBECONFIG=.local/ai-platform-local/kubeconfig mise exec -- kubectl get pods -A
```

## Removal

### `cannot remove network`

A foreign container is attached to the cluster network. Find it, disconnect it and repeat `make local-down`:

```bash
docker network inspect ai-platform-local
```

### `a cache volume is still in use`

A container still holds a cache volume. This happens when `make local-purge PROFILE=ci` is run while the `local` cluster is running: only `local` and `local-lite` have registry caches, and the volumes are shared. Delete the `local` cluster first, then repeat the purge:

```bash
make local-down
make local-purge
```
