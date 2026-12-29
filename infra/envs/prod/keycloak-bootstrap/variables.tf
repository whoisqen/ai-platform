variable "keycloak_url" {
  description = "Admin address of Keycloak, reachable through the VPN."
  type        = string

  validation {
    condition     = startswith(var.keycloak_url, "https://")
    error_message = "keycloak_url: https only."
  }
}
