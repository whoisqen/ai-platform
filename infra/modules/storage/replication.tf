# Copies the state to a replica; secret keys are passed write-only and never reach the state.
resource "nebius_storage_v1_transfer" "state" {
  count = var.state_replication == null ? 0 : 1

  parent_id = var.project_id
  name      = "${var.name}-state-replication"

  source = {
    nebius = {
      region      = var.region
      bucket_name = nebius_storage_v1_bucket.state.name
      access_key  = { access_key_id = var.state_replication.source_access_key_id }
    }
  }

  destination = {
    nebius = {
      region      = var.backup_region
      bucket_name = nebius_storage_v1_bucket.state_replica.name
      access_key  = { access_key_id = var.state_replication.destination_access_key_id }
    }
  }

  sensitive = {
    version = var.state_replication.secrets_version
    source = {
      nebius = { access_key = { secret_access_key = var.state_replication_secrets.source } }
    }
    destination = {
      nebius = { access_key = { secret_access_key = var.state_replication_secrets.destination } }
    }
  }

  infinite           = {}
  overwrite_strategy = "IF_NEWER"
  # Deletions are not replicated: a mistake in the primary bucket does not touch the copy.
  enable_deletes_in_destination = false
}
