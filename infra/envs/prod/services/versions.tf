terraform {
  required_version = ">= 1.13.0"

  required_providers {
    keycloak = {
      source  = "keycloak/keycloak"
      version = "5.12.0"
    }
  }

  # Bucket, key, region and endpoint are passed via -backend-config.
  backend "s3" {
    use_lockfile = true

    skip_credentials_validation = true
    skip_region_validation      = true
    skip_requesting_account_id  = true
    skip_metadata_api_check     = true
  }

  # Encryption method and key are passed only via TF_ENCRYPTION.
  encryption {
    state {
      enforced = true
    }
    plan {
      enforced = true
    }
  }
}

# A service account limited to the platform realm, secret from KEYCLOAK_CLIENT_SECRET.
provider "keycloak" {
  url       = var.keycloak_url
  client_id = "opentofu"
}
