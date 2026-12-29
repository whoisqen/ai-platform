# One-time step before infra/envs/prod/services, see infra/modules/keycloak/README.md.
module "bootstrap" {
  source = "../../../modules/keycloak-bootstrap"

  realm_name = "platform"
}
