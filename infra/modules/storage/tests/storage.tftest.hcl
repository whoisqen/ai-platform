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
    error_message = "Усі бакети з версіями й без політик доступу."
  }

  assert {
    condition = alltrue([
      for bucket in [nebius_storage_v1_bucket.state, nebius_storage_v1_bucket.state_replica] :
      one(bucket.lifecycle_configuration.rules).noncurrent_version_expiration.noncurrent_days == 90 &&
      one(bucket.lifecycle_configuration.rules).status == "ENABLED"
    ])
    error_message = "Старі версії стану зберігаються 90 днів."
  }
}

run "backups_live_in_another_region" {
  command = apply

  assert {
    condition = alltrue([
      for bucket in [nebius_storage_v1_bucket.backup, nebius_storage_v1_bucket.state_replica] :
      bucket.region == "eu-west1" && bucket.parent_id == "project-e00backup"
    ])
    error_message = "Копії лежать в іншому регіоні та проєкті."
  }

  assert {
    condition     = nebius_storage_v1_bucket.state.region == "eu-north1"
    error_message = "Основний стан лежить в основному регіоні."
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
    error_message = "Файлова система ваг захищена від видалення."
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
