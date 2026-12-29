mock_provider "keycloak" {}

variables {
  realm_name = "example"
}

run "master_is_protected_and_ci_is_narrow" {
  command = apply

  assert {
    condition     = output.master_browser_flow == "browser-second-factor" && output.master_direct_grant_flow == "no-password-grant"
    error_message = "The master realm requires a one-time code and refuses password grants."
  }

  assert {
    condition = (
      toset(output.ci_roles) == toset(["manage-realm", "manage-clients", "manage-users"]) &&
      data.keycloak_openid_client.platform_realm.client_id == "example-realm" &&
      alltrue([for role in keycloak_openid_client_service_account_role.ci : role.client_id == data.keycloak_openid_client.platform_realm.id])
    )
    error_message = "The CI account holds roles of the platform realm only."
  }

  assert {
    condition = (
      contains(keycloak_client_scope_assignments.ci.default_scopes, "kc-admin-api") &&
      keycloak_openid_client.ci.service_accounts_enabled &&
      !keycloak_openid_client.ci.standard_flow_enabled &&
      !keycloak_openid_client.ci.direct_access_grants_enabled
    )
    error_message = "The CI account is a service account that reaches the admin API."
  }
}
