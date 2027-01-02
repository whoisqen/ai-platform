terraform {
  required_version = ">= 1.13.0"

  required_providers {
    github = {
      source  = "integrations/github"
      version = "6.13.0"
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

# Owner and token come from GITHUB_OWNER and GITHUB_TOKEN.
provider "github" {}
