terraform {
  required_version = ">= 1.13.0"

  # The state holds client secrets: pass a path under .local/ with -backend-config="path=...".
  backend "local" {}

  required_providers {
    keycloak = {
      source  = "keycloak/keycloak"
      version = "5.12.0"
    }
  }
}

# The administrator comes from KEYCLOAK_USER and KEYCLOAK_PASSWORD.
provider "keycloak" {
  url       = var.keycloak_url
  client_id = "admin-cli"
}
