# Prod nodes

Talos 1.14.9 configuration for Nebius: system nodes (control plane and system pods) and GPU pools. None of this has been run on real Nebius.

| File | Contents |
| --- | --- |
| `gpu-schematic.yaml` | GPU image extensions for Image Factory |
| `all-nodes.yaml` | shared weights filesystem at `/var/mnt/weights` |
| `controlplane.yaml` | without the built-in CNI and kube-proxy, pods on system nodes, audit policy |
| `gpu-worker.yaml` | NVIDIA modules, `providerID`, server name, taint |
| `generate.sh` | assembles the node configuration from these files |

The pool name is the one from the model catalog (`shared`, `closed`, `code`, `deepseek`). `shared` and `shared-preemptible` also get `nvidia.com/device-plugin.config: shared`, which turns on time-slicing.

Check without the cloud: `./tests/cluster/talos_prod_test.sh`.

## Images

| Nodes | Schematic ID | Installer |
| --- | --- | --- |
| system, without extensions | `376567988ad370138ad8b2698212367b8edcb69b5fd68c80be1f2ec7d603b4ba` | digest in `generate.sh` |
| GPU | `7a0d3c7cf37e464c7b709f895e3bf758f8596a6ccf2b7fe89c4a95ed50e2845e` | digest in `generate.sh` |

The schematic ID is the sha256 of the `gpu-schematic.yaml` file, so the file has no comments. The extension versions are determined by the Talos version; for v1.14.9 they are:

| Extension | Version | Digest |
| --- | --- | --- |
| `nvidia-open-gpu-kernel-modules-production` | `595.112.07-v1.14.9` | `sha256:2b6da2158946fe7215ba98446eda5c81283028b8631620367b1706a4562ff396` |
| `nvidia-container-toolkit-production` | `595.112.07-v1.19.1` | `sha256:68c9e2a1a813336866a10099b6dc5bed80f9af087886aff9459de6c762c48d42` |
| `nvidia-fabricmanager-production` | `595.112.07` | `sha256:3c173f3558c1fd0df1affb43a3a13f944a3c4e55edbb061a62128a1c5316b475` |

- Open kernel modules were chosen because they support Ada, Hopper and Blackwell, and Blackwell (B300, RTX PRO 6000) requires exactly them.
- Fabric Manager is needed for NVSwitch (H100, H200, B300 with 8 GPUs). Whether it interferes on L40S or a server with 1 GPU, and whether the hypervisor manages NVSwitch, is not verified.
- When upgrading Talos, change the version and both digests in `generate.sh`, and this table.

When changing Talos, the installer digest is obtained like this:

```bash
curl -sSIL -H 'Accept: application/vnd.oci.image.index.v1+json' \
  https://factory.talos.dev/v2/nocloud-installer/<schematic>/manifests/<version>
```

## Uploading the image to Nebius

Nebius accepts an image in BIOS mode in qcow2 format. For the GPU schematic the `nocloud-amd64.raw.zst` image was checked: it has GRUB in the MBR and a BIOS partition. The `qcow2` itself and the image without extensions were not downloaded or checked. The steps are repeated for both schematics, in the same region as the servers.

```bash
curl -fL -o talos.qcow2 https://factory.talos.dev/image/<schematic>/v1.14.9/nocloud-amd64.qcow2
sha256sum talos.qcow2   # record it in the private repository
aws s3 cp talos.qcow2 s3://<bucket>/talos.qcow2 --endpoint-url https://storage.<region>.nebius.cloud
nebius compute image create --name <name> --parent-id <project> \
  --source-storage-bucket-name <bucket> --source-storage-object-name talos.qcow2
```

The ID of the image without extensions goes into `talos_image_id` of the environment, the ID of the GPU image into `nebius.imageID` of the autoscaler configuration.

## First run

1. Generate the configuration into a directory outside Git. The cluster address is the first address in `system_node_addresses`, because there is no load balancer.

   ```bash
   ./talos/prod/generate.sh https://10.10.1.11:6443 .local/talos/prod shared:h200
   ```

   For logins through Keycloak set `OIDC_ISSUER_URL` (the realm address, HTTPS) and `OIDC_CLIENT_ID` (the token audience), and `OIDC_CA_FILE` if the issuer has a private CA. Pass them on every run: `controlplane.yaml` is written anew each time, also when only a pool is added. The API server then accepts tokens of `platform-admins` only, with users and groups prefixed `oidc:`.

2. Keep `secrets.yaml` together with the other root keys: a node cannot be added without it.
3. Apply the `cluster` state ([infra/envs](../../infra/envs/README.md)), passing `TF_VAR_system_user_data="$(cat .local/talos/prod/controlplane.yaml)"`. The whole configuration, including the keys, ends up in the encrypted state and in the server user data.
4. Over the VPN, bootstrap etcd once on the first node and get the kubeconfig:

   ```bash
   export TALOSCONFIG=.local/talos/prod/talosconfig
   talosctl config endpoint 10.10.1.11 10.10.1.12 10.10.1.13
   talosctl config node 10.10.1.11
   talosctl bootstrap
   talosctl kubeconfig .local/talos/prod/kubeconfig
   ```

5. Install Cilium: the nodes are not Ready until then. Next, the [storage](../../platform/data/storage/prod/README.md).
6. Pass the pool configuration (`<pool>.yaml`) to the adapter as `machineConfigFile`. The adapter substitutes `${PROVIDER_ID}` and `${NODE_NAME}` in it.

## Not verified

- Whether Talos (the `nocloud` platform) reads the user data of a Nebius server.
- The disk name `/dev/vda`.
- DNS and NTP: the node security group lets only TCP 443 and UDP 123 out, while Talos by default queries public DNS on port 53.
- Mounting the `weights` volume on a real server. The adapter attaches filesystems from `nebius.filesystems` ([settings](../../apps/nebius-autoscaler/README.md)); `mountTag` must be `weights`, the same as `tag` in `all-nodes.yaml`.
- Nodes register in the public `discovery.talos.dev` (default Talos behaviour, the data is encrypted).
