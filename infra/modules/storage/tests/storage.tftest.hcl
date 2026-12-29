mock_provider "nebius" {}

variables {
  project_id        = "project-e00test"
  region            = "eu-north1"
  backup_project_id = "project-e00backup"
  backup_region     = "eu-west1"
  name              = "test"
  bucket_names      = ["logs", "traces"]
  weights_gibibytes = 1024
}

run "buckets_are_versioned_and_private" {
  command = apply

  assert {
    condition = alltrue([
      for bucket in concat(
        values(nebius_storage_v1_bucket.this),
        [nebius_storage_v1_bucket.state, nebius_storage_v1_bucket.state_replica, nebius_storage_v1_bucket.backup],
      ) : bucket.versioning_policy == "ENABLED" && bucket.bucket_policy == null
    ])
    error_message = "All buckets are versioned and have no access policies."
  }

  assert {
    condition = alltrue([
      for bucket in [nebius_storage_v1_bucket.state, nebius_storage_v1_bucket.state_replica] :
      one(bucket.lifecycle_configuration.rules).noncurrent_version_expiration.noncurrent_days == 90 &&
      one(bucket.lifecycle_configuration.rules).status == "ENABLED"
    ])
    error_message = "Old state versions are kept for 90 days."
  }
}

run "backups_live_in_another_region" {
  command = apply

  assert {
    condition = alltrue([
      for bucket in [nebius_storage_v1_bucket.backup, nebius_storage_v1_bucket.state_replica] :
      bucket.region == "eu-west1" && bucket.parent_id == "project-e00backup"
    ])
    error_message = "Copies are in another region and project."
  }

  assert {
    condition     = nebius_storage_v1_bucket.state.region == "eu-north1"
    error_message = "The primary state is in the primary region."
  }
}

run "weights_filesystem_is_protected" {
  command = apply

  assert {
    condition = (
      nebius_compute_v1_filesystem.weights.forbid_deletion &&
      nebius_compute_v1_filesystem.weights.type == "NETWORK_SSD" &&
      nebius_compute_v1_filesystem.weights.size_gibibytes == 1024
    )
    error_message = "The weights filesystem is protected from deletion."
  }
}

run "rejects_same_backup_region" {
  command = plan

  variables {
    backup_region = "eu-north1"
  }

  expect_failures = [var.backup_region]
}

run "rejects_region_outside_eu" {
  command = plan

  variables {
    region = "us-central1"
  }

  expect_failures = [var.region]
}

run "rejects_backup_region_outside_eu" {
  command = plan

  variables {
    backup_region = "eu-north2"
  }

  expect_failures = [var.backup_region]
}

run "state_is_not_replicated_without_keys" {
  command = plan

  assert {
    condition     = length(nebius_storage_v1_transfer.state) == 0
    error_message = "Without keys no replication is created."
  }
}

# Plan only: the OpenTofu 1.13 provider mock cannot apply write-only fields.
run "state_is_copied_to_the_replica" {
  command = plan

  variables {
    state_replication         = { source_access_key_id = "key-source", destination_access_key_id = "key-destination", secrets_version = "1" }
    state_replication_secrets = { source = "example-secret", destination = "example-secret" }
  }

  assert {
    condition = (
      nebius_storage_v1_transfer.state[0].source.nebius.bucket_name == "test-state" &&
      nebius_storage_v1_transfer.state[0].source.nebius.region == "eu-north1" &&
      nebius_storage_v1_transfer.state[0].destination.nebius.bucket_name == "test-state-replica" &&
      nebius_storage_v1_transfer.state[0].destination.nebius.region == "eu-west1"
    )
    error_message = "The state is replicated to a replica in another region."
  }

  assert {
    condition = (
      !nebius_storage_v1_transfer.state[0].enable_deletes_in_destination &&
      nebius_storage_v1_transfer.state[0].source.nebius.access_key.secret_access_key == null &&
      nebius_storage_v1_transfer.state[0].destination.nebius.access_key.secret_access_key == null
    )
    error_message = "Deletions are not replicated, and secrets are only in write-only fields."
  }
}
