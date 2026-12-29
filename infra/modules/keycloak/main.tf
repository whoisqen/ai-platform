# Realm of the platform: groups, clients, sessions and second factor of specs/003-identity-security/contracts/groups.md.
locals {
  access = jsondecode(file("${path.module}/access.json"))
  # Both realms get the same login flows; master holds the administrators of the whole server.
  realms = { platform = keycloak_realm.this.id, master = "master" }
  # The coding agent runs on a workstation and cannot keep a client secret.
  public_clients = ["agent-api"]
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
  pkce_code_challenge_method   = "S256"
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

# The built-in browser flow asks for a code only from users who already set one up, so it cannot require it.
# The flows always exist and only the bindings choose them: Keycloak cannot delete a flow while it is bound.
resource "keycloak_authentication_flow" "browser" {
  for_each = local.realms

  realm_id = each.value
  alias    = "browser-second-factor"
}

resource "keycloak_authentication_execution" "cookie" {
  for_each = local.realms

  realm_id          = each.value
  parent_flow_alias = keycloak_authentication_flow.browser[each.key].alias
  authenticator     = "auth-cookie"
  requirement       = "ALTERNATIVE"
  priority          = 10
}

resource "keycloak_authentication_subflow" "forms" {
  for_each = local.realms

  realm_id          = each.value
  parent_flow_alias = keycloak_authentication_flow.browser[each.key].alias
  alias             = "browser-second-factor-forms"
  requirement       = "ALTERNATIVE"
  priority          = 20

  depends_on = [keycloak_authentication_execution.cookie]
}

resource "keycloak_authentication_execution" "credentials_form" {
  for_each = local.realms

  realm_id          = each.value
  parent_flow_alias = keycloak_authentication_subflow.forms[each.key].alias
  authenticator     = "auth-username-password-form"
  requirement       = "REQUIRED"
  priority          = 10
}

# A user without a code generator has to set one up before the login completes.
resource "keycloak_authentication_execution" "otp" {
  for_each = local.realms

  realm_id          = each.value
  parent_flow_alias = keycloak_authentication_subflow.forms[each.key].alias
  authenticator     = "auth-otp-form"
  requirement       = "REQUIRED"
  priority          = 20

  depends_on = [keycloak_authentication_execution.credentials_form]
}

# A password grant skips the second factor, so it is denied even for built-in clients such as admin-cli.
resource "keycloak_authentication_flow" "no_password_grant" {
  for_each = local.realms

  realm_id = each.value
  alias    = "no-password-grant"
}

resource "keycloak_authentication_execution" "deny" {
  for_each = local.realms

  realm_id          = each.value
  parent_flow_alias = keycloak_authentication_flow.no_password_grant[each.key].alias
  authenticator     = "deny-access-authenticator"
  requirement       = "REQUIRED"
}

# Without the second factor the master realm keeps its built-in flows, so a local administrator logs in by password.
resource "keycloak_authentication_bindings" "this" {
  for_each = local.realms

  realm_id     = each.value
  browser_flow = var.require_second_factor ? keycloak_authentication_flow.browser[each.key].alias : "browser"
  direct_grant_flow = (var.require_second_factor || each.key == "platform"
    ? keycloak_authentication_flow.no_password_grant[each.key].alias
  : "direct grant")

  depends_on = [keycloak_authentication_execution.otp, keycloak_authentication_execution.deny]
}
