# Administrator access without Keycloak and VPN

For the case where Keycloak or the VPN is down and `prod` has to be repaired (003, FR-007). Access is by certificate, so it needs neither of them. **This procedure has never been run on a cloud.**

## Before an incident

Keep outside the cluster, in the root key store ([secrets.md](../secrets.md)):

- `talosconfig` and `kubeconfig` (D2), and `secrets.yaml` (R5) to create them again;
- the state password (R1), the state access key (R2), the replication keys (R3) and the Nebius login (R4);
- the values of the `cluster` state: the private `tfvars`, `controlplane.yaml` (D1) and the current VPN user data;
- for the VPN: `store_encryption_key`, `backup_passphrase` and the other secrets of S9, and a key that reads the copies (S11).

Check the certificates once a year: `talosctl --talosconfig <file> config info`.

## Log in without Keycloak and VPN

1. Find your public address from a source you trust. It must be one IPv4 address.
2. Open the two APIs to it for a few hours, at most 8. `-target` keeps the apply to the one rule and what it depends on:

   ```bash
   export TF_VAR_system_user_data="$(cat <private>/controlplane.yaml)"
   export TF_VAR_vpn_user_data="$(cat <private>/vpn-user-data)"
   export TF_VAR_temporary_admin_access="{cidr=\"<address>/32\",expires_at=\"$(date -u -d '+2 hours' +%Y-%m-%dT%H:%M:%SZ)\"}"
   tofu -chdir=infra/envs/prod/cluster plan -var-file=<private>/cluster.tfvars \
     -target=module.network.nebius_vpc_v1_security_rule.temporary_admin -out=admin.tfplan
   tofu -chdir=infra/envs/prod/cluster apply admin.tfplan
   ```

   Initialize the backend first as in [infra/envs](../../infra/envs/README.md). The plan must add one security rule and change nothing else.
3. The nodes have private addresses only, so the rule alone reaches nothing. In the Nebius console add a public address to the network interface of one system node and write it down. This is a manual change allowed in an emergency; undo it below and record it.
4. The node certificates do not name that public address. Talos: put `<public address> <node name>` into `/etc/hosts` of your computer and use the name as the endpoint:

   ```bash
   talosctl --talosconfig <file> -e <node name> -n <private address> version
   ```

5. Kubernetes: keep the certificate check and name the server it was issued for:

   ```bash
   kubectl --kubeconfig <file> --server=https://<public address>:6443 --tls-server-name=kubernetes get nodes
   ```

Never switch certificate verification off. If a name does not match, create a new configuration from `secrets.yaml` with the needed names instead.

## Close the access

Do this as soon as the repair is done. The expiry does not close anything by itself: the rule stays until the next apply after it.

1. Remove the public address from the node and the `/etc/hosts` line.
2. Unset `TF_VAR_temporary_admin_access`, then plan and apply with the same `-target` as above. The plan must delete exactly one rule.
3. Write down who opened the access, when, from which address and what was changed. Move every manual change into Git within a day.

## Restore the VPN

The server is built again from code and its database comes from the 6-hourly copy ([NetBird](../../infra/modules/netbird/README.md#restore-after-a-lost-server)). The VPN server has a public address of its own, so this needs no temporary access.

1. Build the user data with the same `secrets` as before and `restore` set to the reading key. The module is not wired into `infra/envs/` yet, so take its `user_data` output from the root that calls it.
2. Replace the server, and its boot disk if the disk is lost or damaged. This apply has no `-target`, so it needs every variable that is not in `cluster.tfvars`; the replication keys only if `state_replication` is set there. Read the plan before you confirm it:

   ```bash
   export TF_VAR_system_user_data="$(cat <private>/controlplane.yaml)"
   export TF_VAR_vpn_user_data="$(cat <private>/vpn-user-data-restore)"
   read -rs TF_VAR_state_replication_secrets && export TF_VAR_state_replication_secrets="$TF_VAR_state_replication_secrets"  # {source="<key>",destination="<key>"}
   tofu -chdir=infra/envs/prod/cluster apply -var-file=<private>/cluster.tfvars \
     -replace=module.nodes.nebius_compute_v1_instance.vpn \
     -replace=module.nodes.nebius_compute_v1_disk.vpn
   ```

   Leave out the second `-replace` to keep a healthy disk: the database is on it and is then not restored from a copy.
3. After a restore on an empty disk, give the routing peer a new setup key as the NetBird README describes.
4. Build the user data again without `restore`, set `TF_VAR_vpn_user_data` to it and apply in the same shell, so the reading key leaves the server's user data.

## Not verified

- Every step on Nebius, including adding a public address to a running node without replacing it.
- That Talos puts the node name into its API certificate on Nebius, and that the Kubernetes certificate accepts `kubernetes`.
- The login itself in `local`: `make test-admin-access` with `AIP_LIVE=1` (003, T020) has not been run; without it only the configuration is checked.
- The restore of the VPN from a real copy.
