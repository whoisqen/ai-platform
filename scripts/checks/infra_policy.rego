# METADATA
# title: Database port open to the internet or Keycloak realm deletion
# custom:
#   id: USR-INFRA-0001
#   severity: CRITICAL
#   input:
#     selector:
#     - type: json
package user.infra.public_ingress

import rego.v1

# Ports of the platform databases.
database_ports := {3306, 5432, 6333, 6334, 6379, 7474, 7687, 8123, 9000, 27017}

private_networks := {"10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7"}

deny contains res if {
	some rule in input.rules
	public_ingress(rule.values)
	count(ports(rule.values.ingress)) == 0
	res := {"msg": sprintf("%s: ingress from the internet on all ports, including database ports", [rule.address])}
}

deny contains res if {
	some rule in input.rules
	public_ingress(rule.values)
	some port in ports(rule.values.ingress)
	port in database_ports
	res := {"msg": sprintf("%s: database port %d is open to the internet", [rule.address, port])}
}

# A replace also contains "delete"; the realm takes all its users with it.
deny contains res if {
	some change in input.resource_changes
	change.type == "keycloak_realm"
	"delete" in change.actions
	res := {"msg": sprintf("%s: the plan deletes a Keycloak realm with all its users", [change.address])}
}

# Anything that is not an explicit DENY counts as allow; ICMP has no ports.
public_ingress(values) if {
	values.access != "DENY"
	values.protocol != "ICMP"
	is_object(values.ingress)
	public_source(values.ingress)
}

# An empty address list without a source group means any address.
public_source(ingress) if {
	not from_group(ingress)
	count(cidrs(ingress)) == 0
}

public_source(ingress) if {
	some cidr in cidrs(ingress)
	not private(cidr)
}

from_group(ingress) if {
	is_string(ingress.source_security_group_id)
	ingress.source_security_group_id != ""
}

private(cidr) if {
	some network in private_networks
	net.cidr_contains(network, cidr)
}

cidrs(ingress) := {cidr | some cidr in ingress.source_cidrs}

ports(ingress) := {port | some port in ingress.destination_ports}
