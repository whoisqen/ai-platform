terraform {
  required_version = ">= 1.13.0"

  required_providers {
    nebius = {
      source  = "nebius/nebius"
      version = "0.6.103"
    }
  }

  # Бакет, ключ, регіон і endpoint передаються через -backend-config.
  backend "s3" {
    use_lockfile = true

    skip_credentials_validation = true
    skip_region_validation      = true
    skip_requesting_account_id  = true
    skip_metadata_api_check     = true
  }

  # Метод і ключ шифрування передаються лише через TF_ENCRYPTION.
  encryption {
    state {
      enforced = true
    }
    plan {
      enforced = true
    }
  }
}

provider "nebius" {}
