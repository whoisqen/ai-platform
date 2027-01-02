# Retention of database backups (004 T022, FR-005 to FR-008).
# Prefixes follow the backup jobs: 6h/, daily/ and weekly/ (004 T020), openbao/ (004 T021).
locals {
  backup_retention_days = {
    "6h/"      = 3
    "daily/"   = 14
    "weekly/"  = 56
    "openbao/" = 14
  }

  # Action log archive (007 T050): the job deletes at 355 days, this backstop at 320 + 7 after an upload from day 31.
  audit_archive_retention = {
    prefix          = "audit/"
    days            = 320
    noncurrent_days = 7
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
        id         = "expire-audit"
        status     = "ENABLED"
        filter     = { prefix = local.audit_archive_retention.prefix }
        expiration = { days = local.audit_archive_retention.days }
        # fixed: backup_noncurrent_days must not lengthen the 12 months of 004 FR-011
        noncurrent_version_expiration = { noncurrent_days = local.audit_archive_retention.noncurrent_days }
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

# The archive job removes every version of an old object before it uploads, so it needs delete under audit/.
variable "audit_writer_group_id" {
  description = "IAM group that archives the action log; null adds no rule."
  type        = string
  default     = null
}

locals {
  backup_rules = concat(
    var.backup_writer_group_id == null ? [] : [{
      group_id = var.backup_writer_group_id
      paths    = [for prefix in keys(local.backup_retention_days) : "${prefix}*"]
      roles    = ["storage.uploader"]
    }],
    var.audit_writer_group_id == null ? [] : [{
      group_id = var.audit_writer_group_id
      paths    = ["audit/*"]
      roles    = ["storage.object-editor"]
    }],
  )

  backup_policy = length(local.backup_rules) == 0 ? null : { rules = local.backup_rules }
}
