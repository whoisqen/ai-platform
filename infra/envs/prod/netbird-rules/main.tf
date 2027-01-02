# NetBird rules (003 T021), applied through the running VPN server.
data "netbird_policy" "default" {
  for_each = var.adopt_default ? toset(["Default"]) : toset([])

  name = each.key
}

# The allow-all policy that NetBird creates is taken over and switched off.
import {
  for_each = var.adopt_default ? toset(["Default"]) : toset([])
  to       = module.rules.netbird_policy.default
  id       = data.netbird_policy.default[each.key].id
}

module "rules" {
  source = "../../../modules/netbird/rules"

  routed_cidr         = var.routed_cidr
  oidc                = var.oidc
  minimum_versions    = var.minimum_versions
  device_processes    = var.device_processes
  admins_group_exists = var.admins_group_exists
}
