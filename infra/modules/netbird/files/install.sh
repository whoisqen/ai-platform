#!/usr/bin/env bash
# First boot of the VPN server, run by cloud-init; safe to run again.
set -euo pipefail

# The security group lets only HTTPS out.
for list in /etc/apt/sources.list /etc/apt/sources.list.d/*; do
  if [[ -f $list ]]; then sed -i 's|http://|https://|g' "$list"; fi
done
export DEBIAN_FRONTEND=noninteractive
apt-get update
apt-get install -y --no-install-recommends ca-certificates docker.io docker-compose-v2 sqlite3 gpg
systemctl enable --now docker

mkdir -p /var/lib/netbird
if [[ -f /etc/netbird/restore.env ]]; then /usr/local/sbin/netbird-restore --if-empty; fi
# The read key is for the first boot only; a failed restore stops above and keeps it.
rm -f /etc/netbird/restore.env
docker compose -f /etc/netbird/compose.yaml up -d --remove-orphans
systemctl daemon-reload
systemctl enable --now netbird-backup.timer
