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
        [nebius_storage_v1_bucket.state, nebius_storage_v1_bucket.state_replica, nebius_storage_v1_bucket.backup, nebius_storage_v1_bucket.langfuse],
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

run "backup_copies_expire_by_prefix" {
  command = apply

  assert {
    condition = { for rule in nebius_storage_v1_bucket.backup.lifecycle_configuration.rules :
    rule.filter.prefix => rule.expiration.days if try(rule.expiration.days, null) != null } == { "6h/" = 3, "daily/" = 14, "weekly/" = 56, "openbao/" = 14, "audit/" = 320 }
    error_message = "Copies are kept for 3 days, 14 days, 8 weeks, OpenBao 14 days, the action log archive 320 days."
  }

  assert {
    condition = alltrue([
      for rule in nebius_storage_v1_bucket.backup.lifecycle_configuration.rules :
      rule.status == "ENABLED" && rule.noncurrent_version_expiration.noncurrent_days == 7
      if try(rule.expiration.days, null) != null
    ])
    error_message = "A deleted or overwritten copy stays recoverable for 7 days and is then removed."
  }

  assert {
    condition = anytrue([
      for rule in nebius_storage_v1_bucket.backup.lifecycle_configuration.rules :
      try(rule.expiration.expired_object_delete_marker, false) == true
    ])
    error_message = "Delete markers left behind are cleaned up."
  }
}

run "backup_writer_only_uploads" {
  command = apply

  variables {
    backup_writer_group_id = "group-e00backup"
  }

  assert {
    condition = (
      length(nebius_storage_v1_bucket.backup.bucket_policy.rules) == 1 &&
      nebius_storage_v1_bucket.backup.bucket_policy.rules[0].group_id == "group-e00backup" &&
      toset(nebius_storage_v1_bucket.backup.bucket_policy.rules[0].roles) == toset(["storage.uploader"]) &&
      toset(nebius_storage_v1_bucket.backup.bucket_policy.rules[0].paths) == toset(["6h/*", "daily/*", "weekly/*", "openbao/*"])
    )
    error_message = "The writing group gets only the upload role, only on the copy prefixes."
  }
}

run "rejects_short_noncurrent_period" {
  command = plan

  variables {
    backup_noncurrent_days = 1
  }

  expect_failures = [var.backup_noncurrent_days]
}

run "access_log_has_its_own_bucket_for_12_months" {
  command = apply

  assert {
    condition = (
      nebius_storage_v1_bucket.access_log.name == "test-access-log" &&
      nebius_storage_v1_bucket.access_log.versioning_policy == "ENABLED" &&
      nebius_storage_v1_bucket.access_log.bucket_policy == null
    )
    error_message = "The access log has its own versioned bucket."
  }

  assert {
    condition = alltrue([
      for rule in nebius_storage_v1_bucket.access_log.lifecycle_configuration.rules :
      rule.status == "ENABLED" && rule.filter.prefix == "access-log/" &&
      rule.expiration.days == 365 && rule.noncurrent_version_expiration.noncurrent_days == 365
      if try(rule.expiration.days, null) != null
    ])
    error_message = "Records are current for 12 months; expired, overwritten or deleted versions stay 12 months more."
  }

  assert {
    condition = length([
      for rule in nebius_storage_v1_bucket.access_log.lifecycle_configuration.rules : rule
      if try(rule.expiration.days, null) != null
    ]) == 1
    error_message = "Exactly one expiry rule."
  }
}

run "access_log_writer_only_uploads" {
  command = apply

  variables {
    backup_writer_group_id     = "group-e00backup"
    access_log_writer_group_id = "group-e00logs"
  }

  assert {
    condition = (
      length(nebius_storage_v1_bucket.access_log.bucket_policy.rules) == 1 &&
      nebius_storage_v1_bucket.access_log.bucket_policy.rules[0].group_id == "group-e00logs" &&
      toset(nebius_storage_v1_bucket.access_log.bucket_policy.rules[0].roles) == toset(["storage.uploader"]) &&
      toset(nebius_storage_v1_bucket.access_log.bucket_policy.rules[0].paths) == toset(["access-log/*"])
    )
    error_message = "The log writer gets only the upload role, only on the access log."
  }

  assert {
    condition = alltrue([
      for rule in nebius_storage_v1_bucket.backup.bucket_policy.rules :
      rule.group_id == "group-e00backup" && !contains(rule.paths, "access-log/*")
    ])
    error_message = "The backup writer gets nothing of the access log."
  }
}

run "rejects_short_access_log_retention" {
  command = plan

  variables {
    access_log_retention_days = 90
  }

  expect_failures = [var.access_log_retention_days]
}

# A longer recovery window for backups must not stretch the 12-month limit of the action log.
run "audit_archive_expires_within_12_months" {
  command = apply

  variables {
    backup_noncurrent_days = 60
  }

  assert {
    condition = one([
      for rule in nebius_storage_v1_bucket.backup.lifecycle_configuration.rules :
      rule.status == "ENABLED" && rule.expiration.days == 320 && rule.noncurrent_version_expiration.noncurrent_days == 7
      if try(rule.filter.prefix, "") == "audit/"
    ])
    error_message = "Archived actions expire 320 days after upload and versions 7 days later."
  }
}

run "audit_archiver_writes_and_reads_only_the_archive" {
  command = apply

  variables {
    backup_writer_group_id = "group-e00backup"
    audit_writer_group_id  = "group-e00audit"
  }

  assert {
    condition = length(nebius_storage_v1_bucket.backup.bucket_policy.rules) == 2 && one([
      for rule in nebius_storage_v1_bucket.backup.bucket_policy.rules :
      toset(rule.paths) == toset(["audit/*"]) && toset(rule.roles) == toset(["storage.object-editor"])
      if rule.group_id == "group-e00audit"
    ])
    error_message = "The archiver writes, reads and removes objects under audit/ and gets nothing else."
  }

  assert {
    condition = one([
      for rule in nebius_storage_v1_bucket.backup.bucket_policy.rules :
      toset(rule.paths) == toset(["6h/*", "daily/*", "weekly/*", "openbao/*"]) && toset(rule.roles) == toset(["storage.uploader"])
      if rule.group_id == "group-e00backup"
    ])
    error_message = "The backup writer gets nothing of the action log."
  }
}

run "audit_archiver_alone" {
  command = apply

  variables {
    audit_writer_group_id = "group-e00audit"
  }

  assert {
    condition     = length(nebius_storage_v1_bucket.backup.bucket_policy.rules) == 1
    error_message = "Without a backup writer only the archiver rule exists."
  }
}

run "langfuse_bucket_expires_after_30_days" {
  command = apply

  assert {
    condition = (
      nebius_storage_v1_bucket.langfuse.name == "test-langfuse" &&
      nebius_storage_v1_bucket.langfuse.region == "eu-north1" &&
      nebius_storage_v1_bucket.langfuse.parent_id == "project-e00test" &&
      nebius_storage_v1_bucket.langfuse.versioning_policy == "ENABLED" &&
      nebius_storage_v1_bucket.langfuse.bucket_policy == null
    )
    error_message = "Langfuse has a versioned private bucket of its own."
  }

  assert {
    condition = one([
      for rule in nebius_storage_v1_bucket.langfuse.lifecycle_configuration.rules :
      rule.status == "ENABLED" && rule.expiration.days == 30 &&
      rule.noncurrent_version_expiration.noncurrent_days == 1 &&
      rule.abort_incomplete_multipart_upload.days_after_initiation == 1
      if rule.id == "expire"
    ])
    error_message = "Traces live 30 days, replaced versions and unfinished uploads one day."
  }
}

run "rejects_reserved_langfuse_name" {
  command = plan

  variables {
    bucket_names = ["langfuse"]
  }

  expect_failures = [var.bucket_names]
}
