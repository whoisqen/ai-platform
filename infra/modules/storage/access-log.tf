# Access log without texts, kept 12 months (004 T010, FR-011); apart from the database backups and their writer.
variable "access_log_retention_days" {
  description = "Days the access log is kept."
  type        = number
  default     = 365

  validation {
    condition     = var.access_log_retention_days >= 365
    error_message = "The access log is kept for at least 12 months."
  }
}

# Unverified on Nebius that storage.uploader cannot delete objects.
variable "access_log_writer_group_id" {
  description = "IAM group of the log collector; null adds no bucket policy."
  type        = string
  default     = null
}

resource "nebius_storage_v1_bucket" "access_log" {
  parent_id         = var.project_id
  region            = var.region
  name              = "${var.name}-access-log"
  versioning_policy = "ENABLED"

  lifecycle_configuration = {
    rules = [
      {
        id         = "expire-access-log"
        status     = "ENABLED"
        filter     = { prefix = "access-log/" }
        expiration = { days = var.access_log_retention_days }
        # an uploader can overwrite, so the replaced record is kept just as long
        noncurrent_version_expiration = { noncurrent_days = var.access_log_retention_days }
      },
      {
        id         = "remove-delete-markers"
        status     = "ENABLED"
        expiration = { expired_object_delete_marker = true }
      },
    ]
  }

  bucket_policy = var.access_log_writer_group_id == null ? null : {
    rules = [{
      group_id = var.access_log_writer_group_id
      paths    = ["access-log/*"]
      roles    = ["storage.uploader"]
    }]
  }
}
