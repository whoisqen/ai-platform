# Ресурси сервісів з'являються на наступних етапах; поки що стан лише читає виходи cluster.
data "terraform_remote_state" "cluster" {
  backend = "s3"

  config = {
    bucket    = var.state_bucket
    key       = var.state_key
    region    = var.state_region
    endpoints = { s3 = var.state_endpoint }

    skip_credentials_validation = true
    skip_region_validation      = true
    skip_requesting_account_id  = true
    skip_metadata_api_check     = true
  }
}
