output "bucket_ids" {
  value = { for key, bucket in nebius_storage_v1_bucket.this : key => bucket.id }
}

output "state_bucket" {
  value = { id = nebius_storage_v1_bucket.state.id, name = nebius_storage_v1_bucket.state.name }
}

output "state_replica_bucket" {
  value = { id = nebius_storage_v1_bucket.state_replica.id, name = nebius_storage_v1_bucket.state_replica.name }
}

output "backup_bucket" {
  value = { id = nebius_storage_v1_bucket.backup.id, name = nebius_storage_v1_bucket.backup.name }
}

output "weights_filesystem_id" {
  value = nebius_compute_v1_filesystem.weights.id
}

output "state_replication_id" {
  value = one(nebius_storage_v1_transfer.state[*].id)
}

output "backup_bucket_policy" {
  value = nebius_storage_v1_bucket.backup.bucket_policy
}

output "access_log_bucket" {
  value = { id = nebius_storage_v1_bucket.access_log.id, name = nebius_storage_v1_bucket.access_log.name }
}

output "access_log_bucket_policy" {
  value = nebius_storage_v1_bucket.access_log.bucket_policy
}

output "langfuse_bucket" {
  value = { id = nebius_storage_v1_bucket.langfuse.id, name = nebius_storage_v1_bucket.langfuse.name }
}
