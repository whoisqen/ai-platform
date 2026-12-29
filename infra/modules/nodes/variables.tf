variable "project_id" {
  description = "Nebius project ID."
  type        = string
}

variable "region" {
  description = "Region of all servers."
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

variable "subnet_id" {
  type = string
}

variable "system_security_group_ids" {
  description = "Security groups of system nodes."
  type        = list(string)

  validation {
    condition     = length(var.system_security_group_ids) > 0
    error_message = "An empty list means the default group, which allows all traffic."
  }
}

variable "vpn_security_group_ids" {
  description = "Security groups of the VPN server."
  type        = list(string)

  validation {
    condition     = length(var.vpn_security_group_ids) > 0
    error_message = "An empty list means the default group, which allows all traffic."
  }
}

variable "system_node_addresses" {
  description = "Fixed private address per system node; its length is the pool size."
  type        = list(string)

  validation {
    condition = (
      contains([1, 3, 5], length(var.system_node_addresses)) &&
      length(distinct(var.system_node_addresses)) == length(var.system_node_addresses)
    )
    error_message = "System pool: 1, 3 or 5 distinct addresses (etcd quorum)."
  }
}

variable "system_platform" {
  type = string

  validation {
    condition     = startswith(var.system_platform, "cpu-")
    error_message = "GPU pools are created by the autoscaler and are not part of the OpenTofu state."
  }
}

variable "system_preset" {
  type = string
}

variable "system_disk_gibibytes" {
  description = "Size of a system boot disk; M3 disks come in multiples of 93 GiB."
  type        = number

  validation {
    condition     = var.system_disk_gibibytes > 0 && var.system_disk_gibibytes % 93 == 0
    error_message = "system_disk_gibibytes: a multiple of 93."
  }
}

variable "talos_image_id" {
  description = "Disk image with Talos, uploaded beforehand."
  type        = string
}

variable "system_user_data" {
  description = "Talos machine configuration of system nodes; stored in state."
  type        = string
  sensitive   = true
}

variable "vpn_platform" {
  type = string

  validation {
    condition     = startswith(var.vpn_platform, "cpu-")
    error_message = "The VPN server needs no GPU."
  }
}

variable "vpn_preset" {
  type = string
}

variable "vpn_disk_gibibytes" {
  description = "Size of the VPN boot disk; M3 disks come in multiples of 93 GiB."
  type        = number

  validation {
    condition     = var.vpn_disk_gibibytes > 0 && var.vpn_disk_gibibytes % 93 == 0
    error_message = "vpn_disk_gibibytes: a multiple of 93."
  }
}

variable "vpn_image_id" {
  description = "Disk image of the VPN server."
  type        = string
}

variable "vpn_user_data" {
  description = "cloud-init of the VPN server; stored in state."
  type        = string
  sensitive   = true
}

variable "system_filesystems" {
  description = "Shared filesystems of system nodes: mount tag to filesystem ID."
  type        = map(string)
  default     = {}
}
