output "network_id" {
  value = nebius_vpc_v1_network.this.id
}

output "subnet_id" {
  value = nebius_vpc_v1_subnet.this.id
}

output "nodes_security_group_id" {
  value = nebius_vpc_v1_security_group.nodes.id
}

output "vpn_security_group_id" {
  value = nebius_vpc_v1_security_group.vpn.id
}

output "temporary_admin_access_expires_at" {
  description = "Expiry of the open temporary rule; null when it is closed."
  value       = local.temporary_open ? var.temporary_admin_access.expires_at : null
}
