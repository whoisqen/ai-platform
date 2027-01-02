variable "management_url" {
  description = "Address of the NetBird server."
  type        = string

  validation {
    condition     = startswith(var.management_url, "https://")
    error_message = "management_url: https only."
  }
}

variable "adopt_default" {
  description = "Import the allow-all policy; off only in mocked tests, where OpenTofu crashes on import."
  type        = bool
  default     = true
}

variable "routed_cidr" {
  description = "Subnet of the cluster nodes, subnet_cidr of the cluster state."
  type        = string
}

variable "oidc" {
  description = "Client of NetBird in Keycloak; passed via TF_VAR_oidc."
  type = object({
    issuer        = string
    client_id     = string
    client_secret = string
  })
  sensitive = true
}

variable "minimum_versions" {
  type = object({
    netbird = string
    linux   = string
    windows = string
    darwin  = string
    ios     = string
    android = string
  })
}

variable "device_processes" {
  description = "Agent that only company devices run, by path on each system."
  type = list(object({
    linux_path   = optional(string)
    mac_path     = optional(string)
    windows_path = optional(string)
  }))
}

variable "admins_group_exists" {
  description = "Set after the first platform-admins member has logged in."
  type        = bool
  default     = false
}
