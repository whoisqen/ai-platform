variable "name" {
  description = "Prefix of resource names, for example the environment name."
  type        = string
}

variable "project_id" {
  type = string
}

variable "backup_project_id" {
  description = "Project of the backup region."
  type        = string
}

variable "region" {
  description = "Location of the environment."
  type        = string

  validation {
    condition     = contains(["eu-north1", "eu-west1", "eu-west2", "eu-south1"], var.region)
    error_message = "region: only Nebius regions in the EU (eu-north1, eu-west1, eu-west2, eu-south1)."
  }
}

variable "backup_region" {
  type = string
}

variable "gpu_platform" {
  description = "GPU type of the pools that Cluster Autoscaler creates; not an OpenTofu resource."
  type        = string

  validation {
    condition     = startswith(var.gpu_platform, "gpu-")
    error_message = "gpu_platform: a Nebius platform with GPU (gpu-...)."
  }
}

variable "gpu_preset" {
  type = string
}

variable "cidr" {
  type = string
}

variable "subnet_cidr" {
  type = string
}

variable "domain_name" {
  description = "Private zone, with a trailing dot."
  type        = string
}

variable "dns_records" {
  type = map(object({
    type = string
    data = string
    ttl  = optional(number, 300)
  }))
  default = {}
}

variable "system_node_addresses" {
  type = list(string)
}

variable "system_platform" {
  type = string
}

variable "system_preset" {
  type = string
}

variable "system_disk_gibibytes" {
  type = number
}

variable "talos_image_id" {
  type = string
}

variable "system_user_data" {
  type      = string
  sensitive = true
}

variable "vpn_platform" {
  type = string
}

variable "vpn_preset" {
  type = string
}

variable "vpn_disk_gibibytes" {
  type = number
}

variable "vpn_image_id" {
  type = string
}

variable "vpn_user_data" {
  type      = string
  sensitive = true
}

variable "weights_gibibytes" {
  type = number
}

variable "state_replication" {
  description = "Set on the second apply, after the access keys were created by hand."
  type = object({
    source_access_key_id      = string
    destination_access_key_id = string
    secrets_version           = string
  })
  default = null
}

variable "state_replication_secrets" {
  type      = object({ source = string, destination = string })
  default   = null
  sensitive = true
  ephemeral = true
}

variable "temporary_admin_access" {
  description = "Break-glass access to the node APIs from one address (docs/runbooks/admin-access.md); set only in an emergency."
  type = object({
    cidr       = string
    expires_at = string
  })
  default = null
}
