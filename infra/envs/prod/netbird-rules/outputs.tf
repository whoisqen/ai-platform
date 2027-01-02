output "router_setup_key" {
  description = "netbird_router_setup_key of the cluster root."
  value       = module.rules.router_setup_key
  sensitive   = true
}
