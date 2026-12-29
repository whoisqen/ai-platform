output "client_secrets" {
  description = "Secrets of the confidential clients, to be stored in OpenBao."
  value       = module.keycloak.client_secrets
  sensitive   = true
}
