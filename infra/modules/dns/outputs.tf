output "zone_id" {
  value = nebius_dns_v1_zone.this.id
}

output "domain_name" {
  value = var.domain_name
}
