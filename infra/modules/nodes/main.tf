locals {
  system_nodes = { for index, address in var.system_node_addresses : "${var.name}-system-${index + 1}" => address }
}

resource "nebius_vpc_v1_allocation" "system" {
  for_each = local.system_nodes

  parent_id    = var.project_id
  region       = var.region
  name         = each.key
  ipv4_private = { cidr = "${each.value}/32", subnet_id = var.subnet_id }
}

resource "nebius_compute_v1_disk" "system" {
  for_each = local.system_nodes

  parent_id = var.project_id
  region    = var.region
  name      = "${each.key}-boot"
  # Holds the OpenBao unseal key (003/T007); Nebius encrypts only M3 and non-replicated disks on request.
  type            = "NETWORK_SSD_IO_M3"
  size_gibibytes  = var.system_disk_gibibytes
  source_image_id = var.talos_image_id
  disk_encryption = { type = "DISK_ENCRYPTION_MANAGED" }

  # Talos is upgraded with talosctl, not by recreating the disk that holds etcd.
  lifecycle {
    ignore_changes = [source_image_id]
  }
}

resource "nebius_compute_v1_instance" "system" {
  for_each = local.system_nodes

  parent_id            = var.project_id
  region               = var.region
  name                 = each.key
  hostname             = each.key
  resources            = { platform = var.system_platform, preset = var.system_preset }
  cloud_init_user_data = var.system_user_data

  filesystems = length(var.system_filesystems) == 0 ? null : [
    for tag, id in var.system_filesystems :
    { attach_mode = "READ_WRITE", mount_tag = tag, existing_filesystem = { id = id } }
  ]

  boot_disk = {
    attach_mode   = "READ_WRITE"
    existing_disk = { id = nebius_compute_v1_disk.system[each.key].id }
  }

  network_interfaces = [{
    name            = "eth0"
    subnet_id       = var.subnet_id
    ip_address      = { allocation_id = nebius_vpc_v1_allocation.system[each.key].id }
    security_groups = [for id in var.system_security_group_ids : { id = id }]
  }]

  # Later Talos configuration changes are applied with talosctl.
  lifecycle {
    ignore_changes = [cloud_init_user_data]
  }
}

resource "nebius_vpc_v1_allocation" "vpn_public" {
  parent_id   = var.project_id
  region      = var.region
  name        = "${var.name}-vpn-public"
  ipv4_public = { subnet_id = var.subnet_id }
}

resource "nebius_compute_v1_disk" "vpn" {
  parent_id = var.project_id
  region    = var.region
  name      = "${var.name}-vpn-boot"
  # Holds the NetBird databases and keys (003/T021).
  type            = "NETWORK_SSD_IO_M3"
  size_gibibytes  = var.vpn_disk_gibibytes
  source_image_id = var.vpn_image_id
  disk_encryption = { type = "DISK_ENCRYPTION_MANAGED" }

  lifecycle {
    ignore_changes = [source_image_id]
  }
}

resource "nebius_compute_v1_instance" "vpn" {
  parent_id            = var.project_id
  region               = var.region
  name                 = "${var.name}-vpn"
  hostname             = "${var.name}-vpn"
  resources            = { platform = var.vpn_platform, preset = var.vpn_preset }
  cloud_init_user_data = var.vpn_user_data

  boot_disk = {
    attach_mode   = "READ_WRITE"
    existing_disk = { id = nebius_compute_v1_disk.vpn.id }
  }

  network_interfaces = [{
    name              = "eth0"
    subnet_id         = var.subnet_id
    ip_address        = {}
    public_ip_address = { allocation_id = nebius_vpc_v1_allocation.vpn_public.id }
    security_groups   = [for id in var.vpn_security_group_ids : { id = id }]
  }]
}
