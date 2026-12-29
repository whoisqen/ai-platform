# Login flows of one realm: password and one-time code in the browser, no password grant.
# The built-in browser flow asks for a code only from users who already set one up, so it cannot require it.
# The flows always exist and only the bindings choose them: Keycloak cannot delete a flow while it is bound.
resource "keycloak_authentication_flow" "browser" {
  realm_id = var.realm_id
  alias    = "browser-second-factor"
}

resource "keycloak_authentication_execution" "cookie" {
  realm_id          = var.realm_id
  parent_flow_alias = keycloak_authentication_flow.browser.alias
  authenticator     = "auth-cookie"
  requirement       = "ALTERNATIVE"
  priority          = 10
}

resource "keycloak_authentication_subflow" "forms" {
  realm_id          = var.realm_id
  parent_flow_alias = keycloak_authentication_flow.browser.alias
  alias             = "browser-second-factor-forms"
  requirement       = "ALTERNATIVE"
  priority          = 20

  depends_on = [keycloak_authentication_execution.cookie]
}

resource "keycloak_authentication_execution" "credentials_form" {
  realm_id          = var.realm_id
  parent_flow_alias = keycloak_authentication_subflow.forms.alias
  authenticator     = "auth-username-password-form"
  requirement       = "REQUIRED"
  priority          = 10
}

# A user without a code generator has to set one up before the login completes.
resource "keycloak_authentication_execution" "otp" {
  realm_id          = var.realm_id
  parent_flow_alias = keycloak_authentication_subflow.forms.alias
  authenticator     = "auth-otp-form"
  requirement       = "REQUIRED"
  priority          = 20

  depends_on = [keycloak_authentication_execution.credentials_form]
}

# A password grant skips the second factor, so it is denied even for built-in clients such as admin-cli.
resource "keycloak_authentication_flow" "no_password_grant" {
  realm_id = var.realm_id
  alias    = "no-password-grant"
}

resource "keycloak_authentication_execution" "deny" {
  realm_id          = var.realm_id
  parent_flow_alias = keycloak_authentication_flow.no_password_grant.alias
  authenticator     = "deny-access-authenticator"
  requirement       = "REQUIRED"
}

resource "keycloak_authentication_bindings" "this" {
  realm_id          = var.realm_id
  browser_flow      = var.require_second_factor ? keycloak_authentication_flow.browser.alias : "browser"
  direct_grant_flow = keycloak_authentication_flow.no_password_grant.alias

  depends_on = [keycloak_authentication_execution.otp, keycloak_authentication_execution.deny]
}
