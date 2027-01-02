output "region" {
  value = var.region
}

output "gpu_platform" {
  value = var.gpu_platform
}

output "gpu_preset" {
  value = var.gpu_preset
}

output "network_id" {
  value = module.network.network_id
}

output "subnet_id" {
  value = module.network.subnet_id
}

output "nodes_security_group_id" {
  value = module.network.nodes_security_group_id
}

output "system_private_addresses" {
  value = module.nodes.system_private_addresses
}

output "vpn_public_address" {
  value = module.nodes.vpn_public_address
}

output "weights_filesystem_id" {
  value = module.storage.weights_filesystem_id
}

output "state_bucket" {
  value = module.storage.state_bucket
}

output "state_replica_bucket" {
  value = module.storage.state_replica_bucket
}

output "state_replication_id" {
  value = module.storage.state_replication_id
}

output "service_account_ids" {
  value = module.iam.service_account_ids
}

output "backup_writer_group_id" {
  value = module.iam.group_ids["backup-writer"]
}

output "backup_bucket_policy" {
  value = module.storage.backup_bucket_policy
}

output "access_log_bucket" {
  value = module.storage.access_log_bucket
}

output "access_log_bucket_policy" {
  value = module.storage.access_log_bucket_policy
}

output "langfuse_bucket" {
  value = module.storage.langfuse_bucket
}

output "temporary_admin_access_expires_at" {
  value = module.network.temporary_admin_access_expires_at
}

output "service_account_grants" {
  value = module.iam.grants
}
