variable "project_id" {
  description = "Nebius project ID."
  type        = string
}

variable "region" {
  description = "Region of all network resources."
  type        = string

  validation {
    condition     = contains(["eu-north1", "eu-west1", "eu-west2", "eu-south1"], var.region)
    error_message = "region: лише регіони Nebius у ЄС (eu-north1, eu-west1, eu-west2, eu-south1)."
  }
}

variable "name" {
  description = "Prefix of resource names."
  type        = string
}

variable "cidr" {
  description = "Private address block of the network."
  type        = string
}

variable "subnet_cidr" {
  description = "Subnet of the nodes, inside cidr."
  type        = string
}

variable "vpn_public_ports" {
  description = "The only ports open to the internet: self-hosted NetBird (TCP 443, STUN UDP 3478)."
  type = object({
    tcp = list(number)
    udp = list(number)
  })
  default = {
    tcp = [443]
    udp = [3478]
  }

  validation {
    condition = (
      length(var.vpn_public_ports.tcp) >= 1 && length(var.vpn_public_ports.tcp) <= 8 &&
      length(var.vpn_public_ports.udp) >= 1 && length(var.vpn_public_ports.udp) <= 8 &&
      length(setintersection(
        concat(var.vpn_public_ports.tcp, var.vpn_public_ports.udp),
        [3306, 5432, 6333, 6334, 6379, 7474, 7687, 8123, 9000, 27017],
      )) == 0
    )
    error_message = "vpn_public_ports: від 1 до 8 портів на протокол, порти баз даних заборонені."
  }
}
