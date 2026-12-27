resource "nebius_dns_v1_zone" "this" {
  parent_id   = var.project_id
  region      = var.region
  name        = var.name
  domain_name = var.domain_name
  vpc         = { primary_network_id = var.network_id }
}

resource "nebius_dns_v1_record" "this" {
  for_each = var.records

  parent_id     = nebius_dns_v1_zone.this.id
  name          = "${var.name}-${replace(each.key, "@", "apex")}"
  relative_name = each.key
  type          = each.value.type
  data          = each.value.data
  ttl           = each.value.ttl
}
