# Services of the local profile: the realm with second factor off and the fictional test users.
locals {
  users = { for user in yamldecode(file("${path.module}/../../../../clusters/local/users.yaml")).users : user.username => user }
}

module "keycloak" {
  source = "../../../modules/keycloak"

  realm_name            = "platform"
  require_second_factor = false
  redirect_uris = {
    chat        = ["https://assistant.localhost:8443/oauth/openid/callback"]
    agent-api   = ["http://127.0.0.1:8765/callback"]
    argocd      = ["http://localhost:8081/auth/callback"]
    grafana     = ["http://localhost:3000/login/generic_oauth"]
    night-shift = ["http://localhost:2746/oauth2/callback"]
    kubectl     = ["http://localhost:8000", "http://localhost:18000"]
    netbird     = ["https://vpn.localhost/oauth2/callback"]
  }
}

# No passwords here: scripts/local/realm.sh sets them from OpenBao (003/T014).
resource "keycloak_user" "test" {
  for_each = local.users

  realm_id       = module.keycloak.realm_id
  username       = each.value.username
  email          = each.value.email
  email_verified = true
  first_name     = each.value.firstName
  last_name      = each.value.lastName
}

resource "keycloak_user_groups" "test" {
  for_each = local.users

  realm_id  = module.keycloak.realm_id
  user_id   = keycloak_user.test[each.key].id
  group_ids = [for group in each.value.groups : module.keycloak.group_ids[group]]
}
