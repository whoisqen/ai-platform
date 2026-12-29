# NetBird

The VPN of `prod` (003, T021): server, installation, rules and database copies. Not wired into `infra/envs/` and never applied: nothing was run on a real server.

| Part | State | What it gives |
| --- | --- | --- |
| this directory | `cluster` | output `user_data` for `vpn_user_data` of [nodes](../nodes/); no provider resources |
| `rules/` | `services` | groups, network, posture check, policies through the running server |

The security group of [network](../network/) opens TCP 443 and UDP 3478 only, so certificates use the TLS challenge and there is no SSH: the server is changed by building it again.

## Server

Ubuntu image with cloud-init. `files/install.sh` installs Docker and `sqlite3` from the distribution (versions follow the image, not pinned) and starts Traefik, the dashboard and `netbird-server` 0.86.1, images pinned by digest. Geolocation and anonymous metrics are off. The first administrator comes from `admin_email` and `admin_password_hash`, so nobody can claim the open setup page.

## Order of the first installation

1. Generate `secrets` and the password hash (`htpasswd -nBC 12 ""`), keep them with the root keys ([secrets.md](../../../docs/secrets.md), S9).
2. Apply `cluster`, point the public DNS record of `domain` to the VPN address.
3. Log in as the local administrator and create an access token; give it to `rules/` in `NB_PAT`, the URL in `NB_MANAGEMENT_URL`.
4. Import the allow-all policy that NetBird creates, in the root that calls `rules/`, then apply:

   ```hcl
   data "netbird_policy" "default" {
     name = "Default"
   }

   import {
     to = module.netbird_rules.netbird_policy.default
     id = data.netbird_policy.default.id
   }
   ```

   Without the import a second policy named `Default` appears and everything stays allowed.
5. Pass output `router_setup_key` to the server as `router_setup_key` and replace the VPN instance, so cloud-init runs again. The database is on the boot disk: keep the disk, or restore (below).
6. After the first `platform-admins` member has logged in, set `admins_group_exists = true`.

NetBird adds users only to groups it created from the token itself, so department groups are not created here: `jwt_allow_groups` limits who may join, and `staff-to-cluster` covers every verified device (HTTPS only; the applications decide by group).

## Copies

`netbird-backup.timer` copies all databases of `/var/lib/netbird` every 6 hours: SQLite online copy, integrity check, `gpg` with `store_encryption_key`, upload to `6h/netbird/` of the backup bucket, the run before 06:00 UTC also to `daily/netbird/` and on Mondays to `weekly/netbird/`. These prefixes follow the retention of [storage](../storage/) (004, T022). The key on the server needs upload only.

## Restore after a lost server

Apply the server with `restore` (a key that reads the copies) and the same `secrets`. On first boot, when `/var/lib/netbird` has no database, the latest copy of `6h/netbird/` is restored; if the bucket cannot be read or holds no copy, the server does not start. Afterwards apply again without `restore`. A named copy: `netbird-restore netbird-<time>.tar.gz.gpg`; the replaced files are kept in `/var/lib/netbird/replaced.*`.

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
