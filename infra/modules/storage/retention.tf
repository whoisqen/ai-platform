# Retention of database backups (004 T022, FR-005 to FR-008).
# Prefixes 6h/, daily/ and weekly/ follow 004 T020; openbao/ is an assumption until 004 T021.
locals {
  backup_retention_days = {
    "6h/"      = 3
    "daily/"   = 14
    "weekly/"  = 56
    "openbao/" = 14
  }

  backup_lifecycle = {
    rules = concat(
      [for prefix, days in local.backup_retention_days : {
        id         = "expire-${trimsuffix(prefix, "/")}"
        status     = "ENABLED"
        filter     = { prefix = prefix }
        expiration = { days = days }
        # the bucket is versioned: without this the data of an expired copy would stay forever
        noncurrent_version_expiration = { noncurrent_days = var.backup_noncurrent_days }
      }],
      [{
        id         = "remove-delete-markers"
        status     = "ENABLED"
        expiration = { expired_object_delete_marker = true }
      }],
    )
  }
}

variable "backup_noncurrent_days" {
  description = "Days a deleted or overwritten copy stays recoverable."
  type        = number
  default     = 7

  validation {
    # one weekly restore check (FR-009) has to fit in
    condition     = var.backup_noncurrent_days >= 7
    error_message = "Noncurrent copies are kept for at least 7 days."
  }
}

# The group that writes copies gets the upload role only (FR-008); it needs no other grant on the backup bucket.
# Unverified on Nebius that storage.uploader cannot delete objects.
variable "backup_writer_group_id" {
  description = "IAM group that writes backups; null adds no bucket policy."
  type        = string
  default     = null
}

locals {
  backup_policy = var.backup_writer_group_id == null ? null : {
    rules = [{
      group_id = var.backup_writer_group_id
      paths    = [for prefix in keys(local.backup_retention_days) : "${prefix}*"]
      roles    = ["storage.uploader"]
    }]
  }
}
