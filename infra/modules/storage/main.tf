locals {
  state_lifecycle = {
    rules = [{
      id     = "expire-old-state-versions"
      status = "ENABLED"
      noncurrent_version_expiration = {
        noncurrent_days = var.state_noncurrent_days
      }
    }]
  }
}

# Без bucket_policy бакет доступний лише за дозволами IAM.
resource "nebius_storage_v1_bucket" "this" {
  for_each = var.bucket_names

  parent_id         = var.project_id
  region            = var.region
  name              = "${var.name}-${each.value}"
  versioning_policy = "ENABLED"
}

resource "nebius_storage_v1_bucket" "state" {
  parent_id               = var.project_id
  region                  = var.region
  name                    = "${var.name}-state"
  versioning_policy       = "ENABLED"
  lifecycle_configuration = local.state_lifecycle
}

resource "nebius_storage_v1_bucket" "state_replica" {
  parent_id               = var.backup_project_id
  region                  = var.backup_region
  name                    = "${var.name}-state-replica"
  versioning_policy       = "ENABLED"
  lifecycle_configuration = local.state_lifecycle
}

# Строки зберігання копій баз задає етап 004 у retention.tf.
resource "nebius_storage_v1_bucket" "backup" {
  parent_id         = var.backup_project_id
  region            = var.backup_region
  name              = "${var.name}-backup"
  versioning_policy = "ENABLED"
}

resource "nebius_compute_v1_filesystem" "weights" {
  parent_id       = var.project_id
  region          = var.region
  name            = "${var.name}-weights"
  type            = "NETWORK_SSD"
  size_gibibytes  = var.weights_gibibytes
  forbid_deletion = true
}
