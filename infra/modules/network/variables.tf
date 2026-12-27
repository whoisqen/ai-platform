variable "project_id" {
  description = "Nebius project ID."
  type        = string
}

variable "region" {
  description = "Region of all network resources."
  type        = string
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

variable "vpn_port" {
  description = "UDP port of the VPN server, the only one open to the internet."
  type        = number
  default     = 51820

  validation {
    condition = (
      var.vpn_port >= 1024 && var.vpn_port <= 65535 &&
      !contains([3306, 5432, 6333, 6334, 6379, 7474, 7687, 8123, 9000, 27017], var.vpn_port)
    )
    error_message = "vpn_port: порт 1024-65535, не порт бази даних."
  }
}
