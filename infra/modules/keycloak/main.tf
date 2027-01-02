# Realm of the platform: groups, clients, sessions and second factor of specs/003-identity-security/contracts/groups.md.
locals {
  access = jsondecode(file("${path.module}/access.json"))
  # The coding agent runs on a workstation and cannot keep a client secret.
  public_clients = ["agent-api"]
  # Argo Workflows sends no code challenge; its client keeps a secret.
  clients_without_pkce = ["night-shift"]
}

resource "keycloak_realm" "this" {
  realm   = var.realm_name
  enabled = true

  ssl_required                         = "external"
  registration_allowed                 = false
  reset_password_allowed               = false
  edit_username_allowed                = false
  duplicate_emails_allowed             = false
  login_with_email_allowed             = true
  revoke_refresh_token                 = true
  refresh_token_max_reuse              = 0
  access_token_lifespan                = "15m"
  sso_session_idle_timeout             = var.session_idle_timeout
  sso_session_max_lifespan             = var.session_max_lifespan
  offline_session_idle_timeout         = var.session_idle_timeout
  offline_session_max_lifespan         = var.session_max_lifespan
  offline_session_max_lifespan_enabled = true

  security_defenses {
    brute_force_detection {
      permanent_lockout  = false
      max_login_failures = 10
    }
  }

  otp_policy {
    type      = "totp"
    algorithm = "HmacSHA1"
    digits    = 6
    period    = 30
  }
}

resource "keycloak_group" "this" {
  for_each = toset(local.access.groups)

  realm_id = keycloak_realm.this.id
  name     = each.key
}

# Only the authorization code flow is allowed.
resource "keycloak_openid_client" "this" {
  for_each = local.access.services

  realm_id  = keycloak_realm.this.id
  client_id = each.key
  name      = each.key

  access_type                  = contains(local.public_clients, each.key) ? "PUBLIC" : "CONFIDENTIAL"
  standard_flow_enabled        = true
  implicit_flow_enabled        = false
  direct_access_grants_enabled = false
  service_accounts_enabled     = false
  full_scope_allowed           = false
  pkce_code_challenge_method   = contains(local.clients_without_pkce, each.key) ? "" : "S256"
  valid_redirect_uris          = var.redirect_uris[each.key]
}

resource "keycloak_openid_group_membership_protocol_mapper" "groups" {
  for_each = keycloak_openid_client.this

  realm_id   = keycloak_realm.this.id
  client_id  = each.value.id
  name       = "groups"
  claim_name = "groups"
  full_path  = false
}

# Each service accepts only tokens issued for it.
resource "keycloak_openid_audience_protocol_mapper" "audience" {
  for_each = keycloak_openid_client.this

  realm_id                 = keycloak_realm.this.id
  client_id                = each.value.id
  name                     = "audience"
  included_client_audience = each.value.client_id
}

module "login_flows" {
  source = "./login-flows"

  realm_id              = keycloak_realm.this.id
  require_second_factor = var.require_second_factor
}
