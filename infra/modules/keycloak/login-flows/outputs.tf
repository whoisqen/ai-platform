output "browser_flow" {
  value = keycloak_authentication_bindings.this.browser_flow
}

output "direct_grant_flow" {
  value = keycloak_authentication_bindings.this.direct_grant_flow
}
