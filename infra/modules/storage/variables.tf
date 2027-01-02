variable "project_id" {
  description = "Nebius project ID."
  type        = string
}

variable "region" {
  description = "Primary EU region."
  type        = string

  validation {
    condition     = contains(["eu-north1", "eu-west1", "eu-west2", "eu-south1"], var.region)
    error_message = "region: only Nebius regions in the EU (eu-north1, eu-west1, eu-west2, eu-south1)."
  }
}

variable "backup_project_id" {
  description = "Project of the backup region; a single-region project cannot hold another region."
  type        = string
}

variable "backup_region" {
  description = "EU region of the copies, different from region."
  type        = string

  validation {
    condition = (
      contains(["eu-north1", "eu-west1", "eu-west2", "eu-south1"], var.backup_region) &&
      var.backup_region != var.region
    )
    error_message = "backup_region: a region in the EU different from region."
  }
}

variable "name" {
  description = "Prefix of resource names; bucket names are unique per region."
  type        = string
}

variable "bucket_names" {
  description = "Suffixes of additional buckets in the primary region."
  type        = set(string)
  default     = []

  validation {
    condition     = length(setintersection(var.bucket_names, ["state", "state-replica", "backup", "access-log", "langfuse"])) == 0
    error_message = "bucket_names: the names state, state-replica, backup, access-log and langfuse are taken by the module."
  }
}

variable "weights_gibibytes" {
  description = "Size of the shared filesystem for model weights."
  type        = number
}

variable "state_noncurrent_days" {
  description = "Days to keep previous versions of OpenTofu state."
  type        = number
  default     = 90

  validation {
    condition     = var.state_noncurrent_days >= 90
    error_message = "State versions are kept for at least 90 days."
  }
}

variable "state_replication" {
  description = "Access key IDs for copying state to the replica; null disables the copy."
  type = object({
    source_access_key_id      = string
    destination_access_key_id = string
    secrets_version           = string
  })
  default = null
}

variable "state_replication_secrets" {
  description = "Secret keys of state_replication; ephemeral, never stored in state."
  type        = object({ source = string, destination = string })
  default     = null
  sensitive   = true
  ephemeral   = true
}
