terraform {
  required_version = ">= 1.13.0"

  # Applied once by a person: the state stays on that machine, under .local/, and holds the CI secret.
  backend "local" {}

  # Encryption method and key are passed only via TF_ENCRYPTION.
  encryption {
    state {
      enforced = true
    }
    plan {
      enforced = true
    }
  }

  required_providers {
    keycloak = {
      source  = "keycloak/keycloak"
      version = "5.12.0"
    }
  }
}

# The temporary service account of the first start, secret from KEYCLOAK_CLIENT_SECRET; delete it afterwards.
provider "keycloak" {
  url       = var.keycloak_url
  client_id = "bootstrap"
}
