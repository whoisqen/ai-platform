output "system_instance_ids" {
  value = { for name, node in nebius_compute_v1_instance.system : name => node.id }
}

output "system_private_addresses" {
  value = local.system_nodes
}

output "vpn_instance_id" {
  value = nebius_compute_v1_instance.vpn.id
}

output "vpn_public_address" {
  value = split("/", nebius_vpc_v1_allocation.vpn_public.status.details.allocated_cidr)[0]
}
