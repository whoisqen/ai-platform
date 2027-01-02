terraform {
  required_version = ">= 1.13.0"

  required_providers {
    netbird = {
      source  = "netbirdio/netbird"
      version = "0.0.11"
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

# The access token comes from NB_PAT.
provider "netbird" {
  management_url = var.management_url
}
