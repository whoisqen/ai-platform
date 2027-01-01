# Upgrading Talos and Kubernetes

A person upgrades `prod` over the VPN. Nodes are changed **one at a time**: there are three system nodes, and etcd tolerates the absence of only one of them. None of this has been run on real Nebius.

Addresses, keys and etcd snapshots are not committed and not copied into an issue, pull request or CI logs.

## Preparation

1. Read the Talos release notes and the Kubernetes compatibility table. Move no more than one minor version at a time. Check that the installed Cilium supports the new Kubernetes version.
2. A pull request with the new versions:
   - `mise.toml` and `mise.lock` (`talosctl`, `kubectl`);
   - `talos/prod/generate.sh`: `talos_version` and the digests of both installers (for how to obtain them, see [talos/prod](../../talos/prod/README.md));
   - the extension table in `talos/prod/README.md`.
3. Agree a window: services and databases have no replicas, so there will be downtime while pods move.
4. Set up access (keys from `.local/talos/prod/` or the root key storage):

   ```bash
   export TALOSCONFIG=.local/talos/prod/talosconfig KUBECONFIG=.local/talos/prod/kubeconfig
   talosctl config endpoint <system node addresses>
   ```

5. Check the state and take a copy of etcd. The snapshot contains all cluster secrets: keep it only together with the root keys.

   ```bash
   talosctl health -n <first node>
   talosctl etcd members -n <first node>
   talosctl etcd snapshot .local/talos/prod/etcd-$(date +%F).db -n <first node>
   kubectl get nodes
   kubectl get pdb -A
   ```

If the cluster is already unhealthy, do not start the upgrade.

## Talos

Always specify `--image`: the default `talosctl` image is `metal-installer`, while the `prod` nodes use `nocloud-installer`. Take the full reference with tag and digest from `talos/prod/generate.sh`: `system_image` for system nodes, `gpu_image` for GPU nodes.

### System nodes

For each node separately, the next one only after the previous one has been checked successfully:

```bash
talosctl upgrade -n <node> --image <system_image>
talosctl version -n <node>
talosctl health -n <node>
talosctl etcd members -n <node>
kubectl get nodes
kubectl get pods -A --field-selector=status.phase!=Running,status.phase!=Succeeded
```

Continue only when the node is `Ready` with the new version, etcd has three members and the pods are running.

`upgrade` performs cordon and drain itself. If the drain does not finish, find the cause (`kubectl get pdb -A`: a database with a single instance may forbid eviction) and fix it. Do not use `--drain=false` without understanding which pods will be killed.

### GPU nodes

They have a different schematic, and Cluster Autoscaler creates them.

1. Upload the new GPU image to Nebius ([talos/prod](../../talos/prod/README.md), "Uploading the image to Nebius").
2. Generate the pool configuration with the same `generate.sh` and the existing `secrets.yaml`.
3. In the private configuration, update `nebius.imageID` and `machineConfigFile` of the adapter so that new nodes are created already upgraded.
4. Upgrade the existing nodes one at a time: `talosctl upgrade -n <node> --image <gpu_image>`, then check that the node is `Ready` and the cluster sees its GPU again.

### New system nodes

`apply` does not recreate existing disks and does not change node user data. For new nodes to get the new version: upload the image without extensions, update `talos_image_id` in the private configuration and the `SYSTEM_USER_DATA` secret in both GitHub environments with the contents of the new `controlplane.yaml`.

## Kubernetes

Separately from Talos, and after all nodes are upgraded. `upgrade-k8s` itself goes through the control plane and the kubelet of all nodes in turn, so it is run once, with one node in `-n`. Set the version explicitly with `--to`: the default depends on the `talosctl` version.

```bash
talosctl upgrade-k8s -n <first node> --to <version> --dry-run
talosctl upgrade-k8s -n <first node> --to <version> --with-docs=false --with-examples=false
kubectl get nodes
talosctl health -n <first node>
```

`generate.sh` does not pin the Kubernetes version. Before creating new nodes, check the `image` of the components in the generated configuration: it must match the cluster version.

## Rollback

- Talos: `talosctl rollback -n <node>` restores the previous installation on that node. Then revert the versions in Git.
- Kubernetes: repeat `upgrade-k8s` with the previous patch version. Kubernetes does not support going back to the previous minor version: in that case restore from an etcd snapshot.
- A node does not come back: do not touch the others. Cluster recovery from backups is described by stage 009.

## After the upgrade

- All Argo CD applications are Synced and Healthy.
- Delete the local etcd snapshot when it is no longer needed.
- Move manual changes made during the upgrade to Git within a day.

## Not verified

No command was run on the `prod` cluster; it was only checked that the commands and flags exist in `talosctl` 1.14.9. Not verified: duration, drain behaviour with databases, GPU node upgrade, whether the adapter rereads the new `imageID` and `machineConfigFile` without a restart, rollback, and restore from an etcd snapshot.
