mock_provider "nebius" {}

variables {
  project_id  = "project-e00test"
  region      = "eu-north1"
  name        = "test"
  cidr        = "10.10.0.0/16"
  subnet_cidr = "10.10.1.0/24"
}

run "only_vpn_is_public" {
  command = apply

  assert {
    condition = toset([
      for key, rule in nebius_vpc_v1_security_rule.this : key
      if rule.ingress != null && try(rule.ingress.source_security_group_id, null) == null
    ]) == toset(["vpn_public_tcp_in", "vpn_public_udp_in"])
    error_message = "Without a source group only VPN ingress is allowed."
  }

  assert {
    condition = (
      nebius_vpc_v1_security_rule.this["vpn_public_tcp_in"].protocol == "TCP" &&
      tolist(nebius_vpc_v1_security_rule.this["vpn_public_tcp_in"].ingress.destination_ports) == tolist([443]) &&
      nebius_vpc_v1_security_rule.this["vpn_public_udp_in"].protocol == "UDP" &&
      tolist(nebius_vpc_v1_security_rule.this["vpn_public_udp_in"].ingress.destination_ports) == tolist([3478]) &&
      nebius_vpc_v1_security_rule.this["vpn_public_tcp_in"].parent_id == nebius_vpc_v1_security_group.vpn.id &&
      nebius_vpc_v1_security_rule.this["vpn_public_udp_in"].parent_id == nebius_vpc_v1_security_group.vpn.id
    )
    error_message = "Only TCP 443 and UDP 3478 on the VPN server are public."
  }

  assert {
    condition = alltrue([
      for rule in values(nebius_vpc_v1_security_rule.this) :
      rule.ingress.destination_ports != null || rule.protocol == "ANY"
      if rule.ingress != null
    ])
    error_message = "An ingress rule without ports is possible only between nodes."
  }
}

run "traffic_between_nodes_and_egress" {
  command = apply

  assert {
    condition = (
      nebius_vpc_v1_security_rule.this["nodes_self_in"].ingress.source_security_group_id == nebius_vpc_v1_security_group.nodes.id &&
      nebius_vpc_v1_security_rule.this["nodes_self_out"].egress.destination_security_group_id == nebius_vpc_v1_security_group.nodes.id
    )
    error_message = "Nodes must see each other in both directions."
  }

  assert {
    condition = alltrue([
      for rule in values(nebius_vpc_v1_security_rule.this) :
      alltrue([for port in coalesce(rule.egress.destination_ports, [0]) : contains([123, 443], port)])
      if rule.egress != null && try(rule.egress.destination_security_group_id, null) == null
    ])
    error_message = "Only HTTPS and NTP are allowed outbound."
  }

  assert {
    condition = (
      nebius_vpc_v1_security_group.nodes.network_id == nebius_vpc_v1_network.this.id &&
      nebius_vpc_v1_security_group.vpn.network_id == nebius_vpc_v1_network.this.id &&
      nebius_vpc_v1_subnet.this.network_id == nebius_vpc_v1_network.this.id &&
      nebius_vpc_v1_subnet.this.region == "eu-north1"
    )
    error_message = "Groups and the subnet must belong to the module network."
  }
}

run "rejects_database_port_as_public" {
  command = plan

  variables {
    vpn_public_ports = { tcp = [443, 5432], udp = [3478] }
  }

  expect_failures = [var.vpn_public_ports]
}

run "rejects_ssh_as_public" {
  command = plan

  variables {
    vpn_public_ports = { tcp = [443, 22], udp = [3478] }
  }

  expect_failures = [var.vpn_public_ports]
}

run "rejects_kubernetes_api_as_public" {
  command = plan

  variables {
    vpn_public_ports = { tcp = [443, 6443], udp = [3478] }
  }

  expect_failures = [var.vpn_public_ports]
}

run "rejects_talos_api_as_public" {
  command = plan

  variables {
    vpn_public_ports = { tcp = [443, 50000], udp = [3478] }
  }

  expect_failures = [var.vpn_public_ports]
}

run "rejects_extra_udp_as_public" {
  command = plan

  variables {
    vpn_public_ports = { tcp = [443], udp = [3478, 51820] }
  }

  expect_failures = [var.vpn_public_ports]
}

run "rejects_region_outside_eu" {
  command = plan

  variables {
    region = "us-central1"
  }

  expect_failures = [var.region]
}
