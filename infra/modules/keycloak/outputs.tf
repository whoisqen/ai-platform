output "realm_id" {
  description = "ID of the realm."
  value       = keycloak_realm.this.id
}

output "group_ids" {
  description = "Group name to group ID."
  value       = { for name, group in keycloak_group.this : name => group.id }
}

output "access" {
  description = "Service name to the groups that may use it; services enforce it from the groups claim."
  value       = local.access.services
}

output "browser_flows" {
  description = "Login flow bound in each managed realm."
  value       = { for name, binding in keycloak_authentication_bindings.this : name => binding.browser_flow }
}

output "password_grant_flows" {
  description = "Flow that answers password grants in each managed realm."
  value       = { for name, binding in keycloak_authentication_bindings.this : name => binding.direct_grant_flow }
}

output "client_secrets" {
  description = "Secrets of the confidential clients, to be stored in OpenBao."
  value       = { for name, client in keycloak_openid_client.this : name => client.client_secret if !contains(local.public_clients, name) }
  sensitive   = true
}
