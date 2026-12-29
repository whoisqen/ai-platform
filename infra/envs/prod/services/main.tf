# Service resources of the running cluster: its outputs are read from the cluster state.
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

# The second factor stays at its default, required, in the platform and master realms.
module "keycloak" {
  source = "../../../modules/keycloak"

  realm_name    = "platform"
  redirect_uris = var.redirect_uris
}
