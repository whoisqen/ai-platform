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
    condition = [
      for key, rule in nebius_vpc_v1_security_rule.this : key
      if rule.ingress != null && try(rule.ingress.source_security_group_id, null) == null
    ] == ["vpn_tunnel_in"]
    error_message = "Без джерела-групи дозволений лише вхід VPN."
  }

  assert {
    condition = (
      nebius_vpc_v1_security_rule.this["vpn_tunnel_in"].protocol == "UDP" &&
      tolist(nebius_vpc_v1_security_rule.this["vpn_tunnel_in"].ingress.destination_ports) == tolist([51820]) &&
      nebius_vpc_v1_security_rule.this["vpn_tunnel_in"].parent_id == nebius_vpc_v1_security_group.vpn.id
    )
    error_message = "Публічно відкритий лише UDP-порт VPN на сервері VPN."
  }

  assert {
    condition = alltrue([
      for rule in values(nebius_vpc_v1_security_rule.this) :
      rule.ingress.destination_ports != null || rule.protocol == "ANY"
      if rule.ingress != null
    ])
    error_message = "Вхідне правило без портів можливе лише між вузлами."
  }
}

run "traffic_between_nodes_and_egress" {
  command = apply

  assert {
    condition = (
      nebius_vpc_v1_security_rule.this["nodes_self_in"].ingress.source_security_group_id == nebius_vpc_v1_security_group.nodes.id &&
      nebius_vpc_v1_security_rule.this["nodes_self_out"].egress.destination_security_group_id == nebius_vpc_v1_security_group.nodes.id
    )
    error_message = "Вузли мають бачити один одного в обидва боки."
  }

  assert {
    condition = alltrue([
      for rule in values(nebius_vpc_v1_security_rule.this) :
      alltrue([for port in coalesce(rule.egress.destination_ports, [0]) : contains([123, 443], port)])
      if rule.egress != null && try(rule.egress.destination_security_group_id, null) == null
    ])
    error_message = "Назовні дозволені лише HTTPS і NTP."
  }

  assert {
    condition = (
      nebius_vpc_v1_security_group.nodes.network_id == nebius_vpc_v1_network.this.id &&
      nebius_vpc_v1_security_group.vpn.network_id == nebius_vpc_v1_network.this.id &&
      nebius_vpc_v1_subnet.this.network_id == nebius_vpc_v1_network.this.id &&
      nebius_vpc_v1_subnet.this.region == "eu-north1"
    )
    error_message = "Групи та підмережа мають належати мережі модуля."
  }
}

run "rejects_database_port_as_public" {
  command = plan

  variables {
    vpn_port = 5432
  }

  expect_failures = [var.vpn_port]
}
