output "router_setup_key" {
  description = "Goes to router_setup_key of the server."
  value       = netbird_setup_key.router.key
  sensitive   = true
}
