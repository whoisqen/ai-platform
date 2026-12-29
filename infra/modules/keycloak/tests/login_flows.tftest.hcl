mock_provider "keycloak" {}

run "one_time_code_is_required" {
  command = apply

  module {
    source = "./login-flows"
  }

  variables {
    realm_id              = "master"
    require_second_factor = true
  }

  assert {
    condition = (
      keycloak_authentication_execution.credentials_form.requirement == "REQUIRED" &&
      keycloak_authentication_execution.otp.authenticator == "auth-otp-form" &&
      keycloak_authentication_execution.otp.requirement == "REQUIRED" &&
      keycloak_authentication_execution.deny.authenticator == "deny-access-authenticator" &&
      keycloak_authentication_execution.deny.requirement == "REQUIRED" &&
      keycloak_authentication_bindings.this.browser_flow == "browser-second-factor" &&
      keycloak_authentication_bindings.this.direct_grant_flow == "no-password-grant"
    )
    error_message = "A login needs a password and a one-time code; a password grant is denied."
  }
}
