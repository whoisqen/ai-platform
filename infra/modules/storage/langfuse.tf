# Traces and uploads of Langfuse live 30 days (004 T009); these rules replace the lifecycle step of its chart.
resource "nebius_storage_v1_bucket" "langfuse" {
  parent_id         = var.project_id
  region            = var.region
  name              = "${var.name}-langfuse"
  versioning_policy = "ENABLED"

  lifecycle_configuration = {
    rules = [
      {
        id                                = "expire"
        status                            = "ENABLED"
        expiration                        = { days = 30 }
        noncurrent_version_expiration     = { noncurrent_days = 1 }
        abort_incomplete_multipart_upload = { days_after_initiation = 1 }
      },
      {
        id         = "remove-delete-markers"
        status     = "ENABLED"
        expiration = { expired_object_delete_marker = true }
      },
    ]
  }
}
