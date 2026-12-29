output "ci_client_secret" {
  description = "Secret of the CI service account."
  value       = module.bootstrap.ci_client_secret
  sensitive   = true
}
