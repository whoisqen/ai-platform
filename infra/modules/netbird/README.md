# NetBird

The VPN of `prod` (003, T021): server, installation, rules and database copies.

| Part | State | What it gives |
| --- | --- | --- |
| this directory | `cluster` (variable `netbird`) | output `user_data` for `vpn_user_data` of [nodes](../nodes/); no provider resources |
| `rules/` | `netbird-rules`, [`infra/envs/prod/netbird-rules/`](../../envs/prod/netbird-rules/) | groups, network, posture check, policies through the running server |

The security group of [network](../network/) opens TCP 443 and UDP 3478 only, so certificates use the TLS challenge and there is no SSH: the server is changed by building it again.

## Server

Ubuntu image with cloud-init. `files/install.sh` installs Docker and `sqlite3` from the distribution (versions follow the image, not pinned) and starts Traefik, the dashboard and `netbird-server` 0.86.1, images pinned by digest. Geolocation and anonymous metrics are off. The first administrator comes from `admin_email` and `admin_password_hash`, so nobody can claim the open setup page.

## Order of the first installation

1. Generate `secrets` (`backup_passphrase` is its own value, not the datastore key) and the password hash (`htpasswd -nBC 12 ""`), keep them with the root keys ([secrets.md](../../../docs/secrets.md), S9).
2. Create the accounts before the server: apply `cluster` with `-target=module.iam` and any placeholder in `TF_VAR_vpn_user_data`, which creates no VPN server. Then create an access key of the `backup-writer` account by hand.
3. Unset `TF_VAR_vpn_user_data`, apply `cluster` in full with `netbird` and `netbird_secrets` (the key goes there), and point the public DNS record of `domain` to the VPN address.
4. Log in as the local administrator and create an access token; give it in `NB_PAT` to the `netbird-rules` root, the server URL in `management_url`.
5. Apply `netbird-rules`. It imports the allow-all policy that NetBird creates and switches it off; the apply fails while that policy is on.

   If a second policy named `Default` was created without the import, the provider cannot read it and everything stays allowed. To recover: run `tofu state rm module.rules.netbird_policy.default`, delete the new `Default` policy (the one without the allow-all rule) in NetBird, then apply again.
6. Pass output `router_setup_key` to the `cluster` root as `netbird_router_setup_key` and replace the VPN instance, so cloud-init runs again. The database is on the boot disk: keep the disk, or restore (below).

   The setup key is one-off: it joins one peer and expires 7 days after it is created, so pass it within that time. The routing peer keeps its identity on the boot disk: a rebuild on the same disk needs no new key. A server with a new or empty disk needs one: `tofu apply -replace=module.rules.netbird_setup_key.router` in `netbird-rules`, then pass the new output.
7. After the first `platform-admins` member has logged in, set `admins_group_exists = true` in `netbird-rules`.

NetBird adds users only to groups it created from the token itself, so department groups are not created here: `jwt_allow_groups` limits who may join, and `staff-to-cluster` covers every verified device (HTTPS only; the applications decide by group).

## Copies

`netbird-backup.timer` copies all databases of `/var/lib/netbird` every 6 hours: SQLite online copy, integrity check, `gpg` with `backup_passphrase`, upload to `6h/netbird/` of the backup bucket, the run before 06:00 UTC also to `daily/netbird/` and on Mondays to `weekly/netbird/`. These prefixes follow the retention of [storage](../storage/) (004, T022). The key on the server needs upload only.

## Restore after a lost server

Apply the `cluster` root with `netbird_restore` (a key that reads the copies) and the same `secrets`: `store_encryption_key` and `backup_passphrase` are both needed. On first boot, when `/var/lib/netbird` has no database, the latest copy of `6h/netbird/` is restored; if the bucket cannot be read or holds no copy, the server does not start. `restore.copy` picks another one: `daily` or `weekly` for the latest of that tier, or `daily/netbird-<time>.tar.gz.gpg` for a named copy. After a successful restore the server removes the read key from the disk; apply again without `restore` to remove it from the user data. There is no SSH, so another copy means a new server with an empty boot disk.

After a restore on an empty disk the routing peer has lost its identity, and the rules need the running server: first restore it (without `router_setup_key`, or with the spent one, which only keeps the router from joining), then replace the key as in the installation and rebuild on the same disk with the new one. Delete the old router peer in NetBird.

## Checks

```bash
mise exec -- make test-infra                            # server and rules with a mocked provider
mise exec -- make test-netbird-backup                   # copy and restore against a directory
```

## Not verified

- The installation on a Nebius server: cloud-init, `apt` over HTTPS, DNS with the current egress rules (no rule for port 53), certificates, the routing peer, the timer.
- That `storage.uploader` uploads with these `rclone` flags and cannot delete.
- The rules against a live server: import, posture check, the OIDC connector with Keycloak and its `groups` claim, whether the local administrator can still use the dashboard with `jwt_allow_groups`.
- The second factor is set in Keycloak (003, T014), not here. A process check is a weak sign of a company device: a user can copy the file.
