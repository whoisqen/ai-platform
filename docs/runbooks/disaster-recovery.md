# Disaster recovery and relocation

Use this when the cluster is lost, or when the platform has to move to another location. There is no standby cluster: the platform is rebuilt from Git and the database copies.

This procedure was written from the code and has not been run. [Not verified](#not-verified) lists what is known to be missing.

## What is recovered

| Data | Source | Age of the newest copy |
| --- | --- | --- |
| Infrastructure | Git and the OpenTofu state | current |
| OpenBao (all service secrets) | `openbao/` in the backup bucket | up to 6 hours |
| PostgreSQL databases | `6h/postgres/`, `daily/postgres/`, `weekly/postgres/` | up to 6 hours |
| MongoDB (chat history), once [its backup jobs](../../platform/data/backup/README.md) are on | `6h/mongodb/`, `daily/mongodb/`, `weekly/mongodb/` | up to 6 hours |
| NetBird (VPN) | `6h/netbird/`, `daily/netbird/`, `weekly/netbird/` | up to 6 hours |
| Model weights | downloaded again, checked by sha256 | not a copy |

Anything else is lost. The MongoDB jobs are off until `mongodb.enabled`, and without them chat history is lost. Neo4j has no copies; the Qdrant index has none and is rebuilt from the sources. Copies are deleted after 3 days (`6h/`), 14 days (`daily/`, `openbao/`) and 56 days (`weekly/`): see [retention.tf](../../infra/modules/storage/retention.tf).

## Before you start

1. Collect from the root key store what is needed before OpenBao: the state passphrase, the state access key, Nebius access, the Talos `secrets.yaml`, the OpenBao unseal key, the read key of the backup bucket, `backup_passphrase` and the other NetBird server secrets. The list is in [secrets.md](../secrets.md). Without the unseal key the OpenBao copy is useless.
2. Write down the start time and the time after every step: recovery time is a required result.
3. Download the newest copy of each kind from the backup bucket and compare it with its `.sha256` file (`sha256sum -c`). If the newest copy is older than 24 hours, record the data loss before going on. The database dumps hold chat history and account data unencrypted: download into a directory only you can read (`umask 077`) and delete the downloaded copies once [Verify](#verify) passes or when you stop the recovery.
4. Pick the Git commit. If a copy was made by an older service version than `main` has, deploy the commit from the time of the copy first and upgrade afterwards:

   ```bash
   git log -1 --until='<time in the copy name>' origin/main
   ```

Never delete the old buckets, weights filesystem or servers during recovery.

## Recover in the same location

1. State: if it is damaged or lost, restore a previous object version, or point the backend at the replica bucket with `tofu init -reconfigure`, as in [infra/envs](../../infra/envs/README.md). The replica is about 15 minutes behind.
2. Nodes: generate the configuration again with the saved `secrets.yaml`, then apply the `cluster` state and bootstrap etcd. Follow [talos/prod](../../talos/prod/README.md), section on the first run.
3. Access: open the VPN. A rebuilt VPN server restores its database itself when `restore` is set, see [netbird](../../infra/modules/netbird/README.md).
4. Network and storage: install Cilium, then [the CSI driver](../../platform/data/storage/prod/README.md). Check the `weights` mount on every node before installing it.
5. Delivery: install Argo CD from `platform/delivery/argocd/`.
6. OpenBao: create the Secret `openbao-unseal` from the saved key and the TLS Secrets, then install [OpenBao](../../platform/security/openbao/README.md) on an empty volume and restore the snapshot (below).
7. Secrets: install [External Secrets](../../platform/security/external-secrets/README.md) and check that the Secrets appear.
8. Databases: install the [PostgreSQL operator](../../platform/data/postgres/README.md), create the database clusters and restore each dump (below). Restore the MongoDB dump (below) before the chat application takes requests.
9. Services: Keycloak, then the `services` state, then monitoring, the [gateway](../../apps/gateway/README.md) and the [models](../../serving/README.md).
10. Turn the [backup jobs](../../platform/data/backup/README.md) on again only after checks 1 to 5 in [Verify](#verify) pass (check 6 needs the jobs), so that empty databases are not stored as the newest copy.

### Restore the MongoDB dump

Stop the chat application first. The password stays inside the pod and is passed through a pipe, not a file or an argument:

```bash
dump=path/to/copy.archive.gz  # the downloaded and verified copy
kubectl -n librechat exec -i librechat-mongodb-0 -c mongodb -- sh -c '
  exec mongorestore --config=/dev/fd/3 --username="$MONGO_INITDB_ROOT_USERNAME" --authenticationDatabase=admin \
    --drop --gzip --archive --nsInclude="LibreChat.*" 3<<EOF
password: "$MONGO_INITDB_ROOT_PASSWORD"
EOF' <"$dump"
```

### Restore the OpenBao snapshot

A new OpenBao initialises itself, and its administrator may write policies but not restore. Add a temporary restore role:

```bash
export KUBECONFIG=.local/talos/prod/kubeconfig
login() { # role
  kubectl -n openbao create token openbao-admin --audience openbao --duration 10m |
    kubectl -n openbao exec -i openbao-0 -- bao write -field=token auth/kubernetes/login "role=$1" jwt=-
}
remove_restore_access() {
  printf '%s\n' "$(login openbao-admin)" | kubectl -n openbao exec -i openbao-0 -- sh -c '
    read -r BAO_TOKEN; export BAO_TOKEN; status=0
    bao delete auth/kubernetes/role/openbao-restore || status=1
    bao policy delete openbao-restore || status=1
    bao list auth/kubernetes/role || status=1
    bao policy list || status=1
    exit $status'
}
snapshot=path/to/copy.snap  # the downloaded and verified copy
admin=$(login openbao-admin)
printf '%s\n' "$admin" | kubectl -n openbao exec -i openbao-0 -- sh -c '
  read -r BAO_TOKEN; export BAO_TOKEN
  printf "path \"sys/storage/raft/snapshot-force\" { capabilities = [\"update\"] }\n" | bao policy write openbao-restore -
  bao write auth/kubernetes/role/openbao-restore bound_service_account_names=openbao-admin \
    bound_service_account_namespaces=openbao audience=openbao token_policies=openbao-restore token_ttl=10m token_max_ttl=10m'
restore=$(login openbao-restore)
if { printf '%s\n' "$restore"; cat "$snapshot"; } | kubectl -n openbao exec -i openbao-0 -- \
  sh -c 'read -r BAO_TOKEN; export BAO_TOKEN; bao operator raft snapshot restore -force /dev/stdin'; then
  unset admin restore
  kubectl -n openbao delete pod openbao-0
else
  echo 'The restore failed: removing the temporary access' >&2
  remove_restore_access
  unset admin restore
  false  # report the failed restore
fi
```

The restored data replaces the policies and roles, so the temporary role disappears with it. Check `bao status` in the new pod: `Sealed false`. A copy taken while a restore role existed brings it back, so run `remove_restore_access` once the new pod is unsealed.

If the attempt was interrupted, or the removal printed an error, the temporary role and policy may stay. Run `remove_restore_access` before doing anything else, in a new shell after running `export KUBECONFIG=.local/talos/prod/kubeconfig` and defining it and `login` again. Neither of the two lists it prints may contain `openbao-restore`.

### Restore a PostgreSQL dump

The only database cluster defined so far is `keycloak-db` ([database.yaml](../../platform/security/keycloak/templates/database.yaml)). Stop the service that uses the database, then load the dump into the primary pod:

```bash
# Keycloak values; set all four for another database
db_cluster=keycloak-db database=keycloak owner=keycloak dump=path/to/copy.dump
primary=$(kubectl -n postgres get pod -l "cnpg.io/cluster=$db_cluster,cnpg.io/instanceRole=primary" -o name)
kubectl -n postgres exec -i "$primary" -c postgres -- \
  pg_restore --clean --if-exists --no-owner --role="$owner" --exit-on-error -d "$database" <"$dump"
```

Roles are not in the dump: the database `Cluster` recreates them from Git and OpenBao.

## Relocate to another location

Relocation is a recovery into new resources. RTX PRO 6000 exists in the EU only in `eu-south1`, so another location uses H200 in `eu-north1` or `eu-west1`. Check free GPUs and quota there first: nothing is reserved.

Do not change `region` or `backup_region` in the existing state. It would replace the buckets, the backup bucket included. Create a new state with its own `name`, projects and backend key, and leave the old one untouched. The copies are read from the old backup bucket.

1. Create the two projects of the new location by hand and set the values in the private configuration repository:

| Variable | Value |
| --- | --- |
| `name` | new prefix, bucket names are derived from it |
| `project_id` | project in the target region |
| `backup_project_id` | project in the backup region |
| `region` | `eu-north1` or `eu-west1` |
| `backup_region` | another EU region |
| `gpu_platform` | `gpu-h200-sxm` |
| `gpu_preset` | `1gpu-16vcpu-200gb` or `8gpu-128vcpu-1600gb`, as the pool needs |
| `talos_image_id` | the system image uploaded to the target region |
| `vpn_image_id` | the VPN image in the target region |

2. Upload both Talos images to the target region ([talos/prod](../../talos/prod/README.md)). Generate the pool configurations with the type `h200`, for example `shared:h200`.
3. With `TF_ENCRYPTION` set, initialise with the new backend file and check the plan before applying. The same check runs without a cloud account in `infra/envs/prod/tests/relocation.tftest.hcl`:

   ```bash
   tofu -chdir=infra/envs/prod/cluster init -reconfigure -backend-config=path/to/new.tfbackend
   tofu -chdir=infra/envs/prod/cluster plan -var-file=path/to/new.tfvars
   ```

   The plan must only create resources. Stop if it replaces or destroys anything.
4. Autoscaler: in its configuration set the new image ID, `subnet_id`, `nodes_security_group_id`, `weights_filesystem_id`, platform and preset of every pool ([adapter](../../apps/nebius-autoscaler/README.md)).
5. Models: every vLLM release on H200 takes `cardMemoryGiB: 141` from [gpu-types.yaml](../../serving/catalog/gpu-types.yaml). With the default of 96 vLLM would take a larger share of the card than the catalog allows.
6. Prices: change `platform`, `region` and pool presets in `serving/prices.yaml`. H200 costs more per card, so check the monthly limit.
7. Follow [Recover in the same location](#recover-in-the-same-location) from step 2 in the new cluster, with the weights downloaded again.
8. Point DNS to the new VPN address and create the state replication keys of the new buckets.

If there is no 8 x H200 server in the new location, start the Qwen pools and leave DeepSeek waiting.

## Verify

1. All nodes are Ready and every Argo CD application is Synced and Healthy.
2. `bao status` shows `Sealed false`, and every `ExternalSecret` is Ready.
3. Control records made before the loss are present in each restored database, with the same values.
4. A test user signs in, sees the chat history and has the same groups and rights.
5. A request to each model is answered.
6. A new copy of every kind appears in the new backup bucket.
7. Record the steps, their duration and the age of the copies in the disaster recovery verification report ([structure](../structure.md)).

## Not verified

- No step was run on Nebius or on a restored cluster. The destroy-and-restore test `tests/disaster/full_test.sh` (009 T007) has never run on a cluster; it restores only OpenBao in the local profile and stops at its preflight until that profile has the backup job.
- The prod profile under `clusters/` and the Argo CD applications for OpenBao, PostgreSQL and the backup jobs are not in the repository, so their installation here is manual.
- Only the Keycloak database has a `Cluster`, and it is not yet listed in `backup.databases` of the [dump jobs](../../platform/data/postgres/README.md), so no dump of it is made until it is added.
- The `mongorestore` into the chat database pod was never run, only the dump and restore between throwaway containers (`make test-restore-mongo`).
- The OpenBao restore and the `pg_restore` into a CloudNativePG pod were never run.
- The relocation target of one working day has not been measured. Free GPUs on the day of the move are unknown.
- Card memory in [gpu-types.yaml](../../serving/catalog/gpu-types.yaml) was not read from a server.
