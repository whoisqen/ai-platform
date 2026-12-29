# Applied once with the bootstrap account: everything that needs rights in the master realm.
locals {
  # Roles of the <realm>-realm client of master; groups need manage-users.
  ci_roles = ["manage-realm", "manage-clients", "manage-users"]
}

# Only creates the realm; its settings belong to the keycloak module, applied by CI.
resource "keycloak_realm" "platform" {
  realm   = var.realm_name
  enabled = true

  # Never destroy this root: that deletes the realm, which OpenTofu cannot protect in a tested module.
  lifecycle {
    ignore_changes = all
  }
}

# Administrators of the whole server: CI cannot change this.
module "master_login_flows" {
  source = "../keycloak/login-flows"

  realm_id              = "master"
  require_second_factor = true
}

resource "keycloak_openid_client" "ci" {
  realm_id  = "master"
  client_id = var.ci_client_id
  name      = var.ci_client_id

  access_type                  = "CONFIDENTIAL"
  service_accounts_enabled     = true
  standard_flow_enabled        = false
  implicit_flow_enabled        = false
  direct_access_grants_enabled = false
}

# Keycloak 26.8 answers 401 on the admin API to a token without the kc-admin-api scope.
resource "keycloak_client_scope_assignments" "ci" {
  realm_id  = "master"
  client_id = keycloak_openid_client.ci.id

  default_scopes  = ["acr", "basic", "email", "kc-admin-api", "profile", "roles", "service_account", "web-origins"]
  optional_scopes = []
}

data "keycloak_openid_client" "platform_realm" {
  realm_id  = "master"
  client_id = "${keycloak_realm.platform.realm}-realm"
}

data "keycloak_role" "ci" {
  for_each = toset(local.ci_roles)

  realm_id  = "master"
  client_id = data.keycloak_openid_client.platform_realm.id
  name      = each.key
}

resource "keycloak_openid_client_service_account_role" "ci" {
  for_each = data.keycloak_role.ci

  realm_id                = "master"
  service_account_user_id = keycloak_openid_client.ci.service_account_user_id
  client_id               = data.keycloak_openid_client.platform_realm.id
  role                    = each.value.name
}
