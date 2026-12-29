output "ci_client_secret" {
  description = "Secret of the CI service account, to be stored in OpenBao and the CI environment."
  value       = keycloak_openid_client.ci.client_secret
  sensitive   = true
}

output "ci_roles" {
  description = "Roles of the CI account, all in the <realm>-realm client."
  value       = sort([for role in keycloak_openid_client_service_account_role.ci : role.role])
}

output "master_browser_flow" {
  value = module.master_login_flows.browser_flow
}

output "master_direct_grant_flow" {
  value = module.master_login_flows.direct_grant_flow
}
