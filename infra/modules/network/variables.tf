variable "project_id" {
  description = "Nebius project ID."
  type        = string
}

variable "region" {
  description = "Region of all network resources."
  type        = string

  validation {
    condition     = contains(["eu-north1", "eu-west1", "eu-west2", "eu-south1"], var.region)
    error_message = "region: only Nebius regions in the EU (eu-north1, eu-west1, eu-west2, eu-south1)."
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
      length(var.vpn_public_ports.tcp) >= 1 && length(var.vpn_public_ports.udp) >= 1 &&
      alltrue([for port in var.vpn_public_ports.tcp : contains([443], port)]) &&
      alltrue([for port in var.vpn_public_ports.udp : contains([3478], port)])
    )
    error_message = "vpn_public_ports: only NetBird ports are allowed: TCP 443 and UDP 3478."
  }
}

variable "temporary_admin_access" {
  description = "Opens the Kubernetes and Talos APIs of the nodes to one address until expires_at (RFC 3339, at most 8 hours ahead)."
  type = object({
    cidr       = string
    expires_at = string
  })
  default = null

  validation {
    condition = var.temporary_admin_access == null ? true : (
      can(cidrnetmask(var.temporary_admin_access.cidr)) &&
      endswith(var.temporary_admin_access.cidr, "/32") &&
      var.temporary_admin_access.cidr != "0.0.0.0/32"
    )
    error_message = "temporary_admin_access.cidr: exactly one IPv4 address with /32."
  }

  validation {
    condition = var.temporary_admin_access == null ? true : try(
      timecmp(var.temporary_admin_access.expires_at, timeadd(plantimestamp(), "8h")) <= 0, false
    )
    error_message = "temporary_admin_access.expires_at: an RFC 3339 time at most 8 hours ahead."
  }
}
