variable "state_bucket" {
  description = "Bucket that holds the cluster state."
  type        = string
}

variable "state_key" {
  description = "Object key of the cluster state."
  type        = string
}

variable "state_region" {
  type = string
}

variable "state_endpoint" {
  type = string

  validation {
    condition     = startswith(var.state_endpoint, "https://")
    error_message = "state_endpoint: https only."
  }
}

variable "keycloak_url" {
  description = "Admin address of Keycloak, reachable through the VPN."
  type        = string

  validation {
    condition     = startswith(var.keycloak_url, "https://")
    error_message = "keycloak_url: https only."
  }
}

variable "redirect_uris" {
  description = "Allowed redirect URIs of every service."
  type        = map(list(string))
}

variable "adopt_realm" {
  description = "Import the realm created by keycloak-bootstrap; off only in mocked tests, where OpenTofu crashes on import."
  type        = bool
  default     = true
}
