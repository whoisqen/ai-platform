output "user_data" {
  description = "cloud-init of the VPN server (vpn_user_data of the cluster state)."
  sensitive   = true
  value       = "#cloud-config\n${yamlencode({ write_files = local.write_files, runcmd = [["/usr/local/sbin/netbird-install"]] })}"
}
