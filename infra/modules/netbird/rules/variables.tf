variable "routed_cidr" {
  description = "Subnet of the cluster nodes reached through the VPN."
  type        = string

  validation {
    condition     = can(cidrhost(var.routed_cidr, 0)) && !endswith(var.routed_cidr, "/0")
    error_message = "routed_cidr: one private subnet."
  }
}

variable "oidc" {
  description = "Client of NetBird in the company login (Keycloak), with a groups claim."
  type = object({
    issuer        = string
    client_id     = string
    client_secret = string
  })
  sensitive = true
}

variable "minimum_versions" {
  description = "Oldest NetBird client and operating systems that may connect."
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

  validation {
    condition     = length(var.device_processes) > 0
    error_message = "device_processes: without it any device with a new enough system is let in."
  }
}

variable "admins_group_exists" {
  description = "Set after the first platform-admins member has logged in: NetBird creates the group then."
  type        = bool
  default     = false
}
