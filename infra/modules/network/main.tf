locals {
  anywhere    = ["0.0.0.0/0"]
  admin_ports = [443, 6443, 50000] # HTTPS, Kubernetes API, Talos API

  # Anything not listed here is forbidden: traffic without a matching rule is dropped.
  rules = {
    nodes_self_in     = { group = "nodes", direction = "ingress", protocol = "ANY", ports = null, cidrs = null, peer = "nodes" }
    nodes_self_out    = { group = "nodes", direction = "egress", protocol = "ANY", ports = null, cidrs = null, peer = "nodes" }
    nodes_admin_in    = { group = "nodes", direction = "ingress", protocol = "TCP", ports = local.admin_ports, cidrs = null, peer = "vpn" }
    nodes_https_out   = { group = "nodes", direction = "egress", protocol = "TCP", ports = [443], cidrs = local.anywhere, peer = null }
    nodes_ntp_out     = { group = "nodes", direction = "egress", protocol = "UDP", ports = [123], cidrs = local.anywhere, peer = null }
    vpn_public_tcp_in = { group = "vpn", direction = "ingress", protocol = "TCP", ports = var.vpn_public_ports.tcp, cidrs = local.anywhere, peer = null }
    vpn_public_udp_in = { group = "vpn", direction = "ingress", protocol = "UDP", ports = var.vpn_public_ports.udp, cidrs = local.anywhere, peer = null }
    vpn_to_nodes_out  = { group = "vpn", direction = "egress", protocol = "TCP", ports = local.admin_ports, cidrs = null, peer = "nodes" }
    vpn_https_out     = { group = "vpn", direction = "egress", protocol = "TCP", ports = [443], cidrs = local.anywhere, peer = null }
    vpn_ntp_out       = { group = "vpn", direction = "egress", protocol = "UDP", ports = [123], cidrs = local.anywhere, peer = null }
  }

  # Break-glass access without Keycloak and VPN (FR-007); the first apply after the expiry removes the rule.
  temporary_open = var.temporary_admin_access == null ? false : timecmp(var.temporary_admin_access.expires_at, plantimestamp()) > 0

  group_ids = {
    nodes = nebius_vpc_v1_security_group.nodes.id
    vpn   = nebius_vpc_v1_security_group.vpn.id
  }
}

resource "nebius_vpc_v1_pool" "this" {
  parent_id  = var.project_id
  region     = var.region
  name       = "${var.name}-private"
  version    = "IPV4"
  visibility = "PRIVATE"
  cidrs      = [{ cidr = var.cidr }]
}

resource "nebius_vpc_v1_network" "this" {
  parent_id          = var.project_id
  region             = var.region
  name               = var.name
  ipv4_private_pools = { pools = [{ id = nebius_vpc_v1_pool.this.id }] }
}

resource "nebius_vpc_v1_subnet" "this" {
  parent_id  = var.project_id
  region     = var.region
  name       = "${var.name}-nodes"
  network_id = nebius_vpc_v1_network.this.id

  ipv4_private_pools = {
    use_network_pools = false
    pools             = [{ cidrs = [{ cidr = var.subnet_cidr }] }]
  }
}

resource "nebius_vpc_v1_security_group" "nodes" {
  parent_id  = var.project_id
  region     = var.region
  name       = "${var.name}-nodes"
  network_id = nebius_vpc_v1_network.this.id
}

resource "nebius_vpc_v1_security_group" "vpn" {
  parent_id  = var.project_id
  region     = var.region
  name       = "${var.name}-vpn"
  network_id = nebius_vpc_v1_network.this.id
}

resource "nebius_vpc_v1_security_rule" "this" {
  for_each = local.rules

  parent_id = local.group_ids[each.value.group]
  name      = replace(each.key, "_", "-")
  access    = "ALLOW"
  protocol  = each.value.protocol
  type      = "STATEFUL"

  ingress = each.value.direction == "ingress" ? {
    source_cidrs             = each.value.cidrs
    source_security_group_id = each.value.peer == null ? null : local.group_ids[each.value.peer]
    destination_ports        = each.value.ports
  } : null

  egress = each.value.direction == "egress" ? {
    destination_cidrs             = each.value.cidrs
    destination_security_group_id = each.value.peer == null ? null : local.group_ids[each.value.peer]
    destination_ports             = each.value.ports
  } : null
}

resource "nebius_vpc_v1_security_rule" "temporary_admin" {
  count = local.temporary_open ? 1 : 0

  parent_id = local.group_ids.nodes
  name      = "temporary-admin-in"
  access    = "ALLOW"
  protocol  = "TCP"
  type      = "STATEFUL"

  # Kubernetes API and Talos API only.
  ingress = {
    source_cidrs      = [var.temporary_admin_access.cidr]
    destination_ports = [6443, 50000]
  }
}
