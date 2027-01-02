mock_provider "nebius" {
  # Each group needs its own ID, or the policy rules cannot be told apart.
  override_resource {
    target = module.iam.nebius_iam_v1_group.this["backup-writer"]
    values = { id = "group-backup-writer" }
  }

  override_resource {
    target = module.iam.nebius_iam_v1_group.this["access-log-writer"]
    values = { id = "group-access-log-writer" }
  }

  override_resource {
    target = module.iam.nebius_iam_v1_group.this["audit-archiver"]
    values = { id = "group-audit-archiver" }
  }

  override_resource {
    target = module.iam.nebius_iam_v1_group.this["langfuse"]
    values = { id = "group-langfuse" }
  }

  mock_resource "nebius_vpc_v1_allocation" {
    defaults = {
      status = {
        state  = "ALLOCATED"
        static = true
        assignment = {
          load_balancer     = { id = "" }
          network_interface = { instance_id = "", name = "", type = "" }
        }
        details = {
          allocated_cidr = "203.0.113.10/32"
          pool_id        = "vpcpool-e00test"
          subnet_id      = "vpcsubnet-e00test"
          version        = "IPV4"
        }
      }
    }
  }
}

variables {
  name                  = "test"
  project_id            = "project-e00test"
  backup_project_id     = "project-e00backup"
  region                = "eu-north1"
  backup_region         = "eu-west1"
  cidr                  = "10.10.0.0/16"
  subnet_cidr           = "10.10.1.0/24"
  domain_name           = "test.internal."
  system_node_addresses = ["10.10.1.11", "10.10.1.12", "10.10.1.13"]
  system_platform       = "cpu-d3"
  system_preset         = "8vcpu-32gb"
  system_disk_gibibytes = 93
  talos_image_id        = "image-talos"
  system_user_data      = "example-config"
  vpn_platform          = "cpu-d3"
  vpn_preset            = "2vcpu-8gb"
  vpn_disk_gibibytes    = 93
  vpn_image_id          = "image-vpn"
  vpn_user_data         = "example-config"
  weights_gibibytes     = 1024
  gpu_platform          = "gpu-h200-sxm"
  gpu_preset            = "8gpu-128vcpu-1600gb"
}

run "location_and_gpu_type_come_from_variables" {
  command = apply

  variables {
    region        = "eu-west1"
    backup_region = "eu-north1"
  }

  assert {
    condition     = output.region == "eu-west1" && output.gpu_platform == "gpu-h200-sxm" && output.gpu_preset == "8gpu-128vcpu-1600gb"
    error_message = "Location and GPU type are set by variables."
  }

  assert {
    condition     = output.state_bucket.name == "test-state" && output.state_replica_bucket.name == "test-state-replica"
    error_message = "The environment creates the state bucket and its replica."
  }
}

run "backup_writer_only_uploads" {
  command = apply

  assert {
    condition     = output.backup_writer_group_id != null && output.backup_writer_group_id == module.iam.group_ids["backup-writer"]
    error_message = "The environment has its own group for writing backups."
  }

  assert {
    condition = one([
      for rule in output.backup_bucket_policy.rules :
      toset(rule.roles) == toset(["storage.uploader"]) && !contains(rule.paths, "audit/*")
      if rule.group_id == output.backup_writer_group_id
    ])
    error_message = "The backup bucket lets the writer group upload only, so it cannot delete copies."
  }
}

run "replication_is_off_without_keys" {
  command = apply

  assert {
    condition     = output.state_replication_id == null
    error_message = "Without keys no state replication is created."
  }
}

# Plan only: the OpenTofu 1.13 provider mock cannot apply write-only fields.
run "environment_passes_replication_keys" {
  command = plan

  variables {
    state_replication         = { source_access_key_id = "key-source", destination_access_key_id = "key-destination", secrets_version = "1" }
    state_replication_secrets = { source = "example-secret", destination = "example-secret" }
  }

  assert {
    condition     = output.region == "eu-north1"
    error_message = "A plan with state replication must succeed."
  }
}

run "rejects_region_outside_eu" {
  command = plan

  variables {
    region = "us-central1"
  }

  expect_failures = [var.region]
}

run "rejects_cpu_platform_as_gpu" {
  command = plan

  variables {
    gpu_platform = "cpu-d3"
  }

  expect_failures = [var.gpu_platform]
}

run "admin_access_from_the_internet_is_closed_by_default" {
  command = apply

  assert {
    condition     = output.temporary_admin_access_expires_at == null
    error_message = "Nothing is open unless temporary_admin_access is set."
  }
}

# An expiry one hour ahead, taken from the module tests of the network.
run "clock" {
  module {
    source = "../../../modules/network/tests/clock"
  }
}

run "temporary_admin_access_reaches_the_network_module" {
  command = apply

  variables {
    temporary_admin_access = { cidr = "203.0.113.7/32", expires_at = run.clock.soon }
  }

  assert {
    condition     = output.temporary_admin_access_expires_at == var.temporary_admin_access.expires_at
    error_message = "The value must open the rule of the network module."
  }
}

run "expired_admin_access_opens_nothing" {
  command = apply

  variables {
    temporary_admin_access = { cidr = "203.0.113.7/32", expires_at = "2020-01-01T00:00:00Z" }
  }

  assert {
    condition     = output.temporary_admin_access_expires_at == null
    error_message = "An expired value opens nothing."
  }
}

run "log_writers_get_only_their_own_prefix" {
  command = apply

  assert {
    condition = (
      length(output.access_log_bucket_policy.rules) == 1 &&
      output.access_log_bucket_policy.rules[0].group_id == module.iam.group_ids["access-log-writer"] &&
      toset(output.access_log_bucket_policy.rules[0].roles) == toset(["storage.uploader"])
    )
    error_message = "The log collector has its own group that only uploads the access log."
  }

  assert {
    condition = length(output.backup_bucket_policy.rules) == 2 && one([
      for rule in output.backup_bucket_policy.rules : toset(rule.paths) == toset(["audit/*"])
      if rule.group_id == module.iam.group_ids["audit-archiver"]
    ])
    error_message = "The action log archiver has its own group, limited to audit/."
  }

  assert {
    condition = alltrue([
      for account in ["backup-writer", "access-log-writer", "audit-archiver"] :
      length([for key in keys(output.service_account_grants) : key if startswith(key, "${account}/")]) == 0
    ])
    error_message = "Writers have no grants outside their bucket policy."
  }
}

run "langfuse_writes_only_its_bucket" {
  command = apply

  assert {
    condition = (
      output.langfuse_bucket.name == "test-langfuse" &&
      length([for key in keys(output.service_account_grants) : key if startswith(key, "langfuse/")]) == 1 &&
      output.service_account_grants["langfuse/0"].resource_id == output.langfuse_bucket.id &&
      output.service_account_grants["langfuse/0"].role == "storage.object-editor"
    )
    error_message = "Langfuse may change objects of its bucket only."
  }
}

run "vpn_user_data_is_passed_as_is_by_default" {
  command = apply

  assert {
    condition     = length(module.netbird) == 0
    error_message = "Without netbird values the server configuration comes from vpn_user_data."
  }
}

run "netbird_builds_the_vpn_user_data" {
  command = apply

  variables {
    vpn_user_data = null
    netbird       = { domain = "vpn.example.test", acme_email = "ops@example.test", admin_email = "admin@example.test" }
    netbird_secrets = {
      admin_password_hash      = "$2y$12$abcdefghijklmnopqrstuuabcdefghijklmnopqrstuvwxyz01234"
      store_encryption_key     = "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA="
      relay_secret             = "rrrrrrrrrrrrrrrrrrrrrrrrrrrrrrrr"
      session_cookie_key       = "00000000000000000000000000000000"
      backup_passphrase        = "pppppppppppppppppppppppppppppppp"
      backup_access_key_id     = "key-e00example"
      backup_secret_access_key = "example-secret"
    }
  }

  assert {
    condition = (
      length(module.netbird) == 1 &&
      startswith(module.netbird[0].user_data, "#cloud-config") &&
      strcontains(module.netbird[0].user_data, "BUCKET=test-backup")
    )
    error_message = "The NetBird server is configured to copy into the backup bucket."
  }
}

run "rejects_two_vpn_configurations" {
  command = plan

  variables {
    netbird = { domain = "vpn.example.test", acme_email = "ops@example.test", admin_email = "admin@example.test" }
    netbird_secrets = {
      admin_password_hash      = "$2y$12$abcdefghijklmnopqrstuuabcdefghijklmnopqrstuvwxyz01234"
      store_encryption_key     = "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA="
      relay_secret             = "rrrrrrrrrrrrrrrrrrrrrrrrrrrrrrrr"
      session_cookie_key       = "00000000000000000000000000000000"
      backup_passphrase        = "pppppppppppppppppppppppppppppppp"
      backup_access_key_id     = "key-e00example"
      backup_secret_access_key = "example-secret"
    }
  }

  expect_failures = [var.vpn_user_data]
}

run "rejects_no_vpn_configuration" {
  command = plan

  variables {
    vpn_user_data = null
  }

  expect_failures = [var.vpn_user_data]
}
