mock_provider "nebius" {
  mock_resource "nebius_vpc_v1_allocation" {
    defaults = {
      status = {
        state  = "ALLOCATED"
        static = true
        assignment = {
          load_balancer     = { id = "" }
          network_interface = { instance_id = "", name = "", type = "" }
        }
        details = {
          allocated_cidr = "203.0.113.10/32"
          pool_id        = "vpcpool-e00test"
          subnet_id      = "vpcsubnet-e00test"
          version        = "IPV4"
        }
      }
    }
  }
}

variables {
  project_id                = "project-e00test"
  region                    = "eu-north1"
  name                      = "test"
  subnet_id                 = "subnet-test"
  system_security_group_ids = ["sg-nodes"]
  vpn_security_group_ids    = ["sg-vpn"]
  system_node_addresses     = ["10.10.1.11", "10.10.1.12", "10.10.1.13"]
  system_platform           = "cpu-d3"
  system_preset             = "8vcpu-32gb"
  system_disk_gibibytes     = 93
  talos_image_id            = "image-talos"
  system_user_data          = "example-config"
  vpn_platform              = "cpu-d3"
  vpn_preset                = "2vcpu-8gb"
  vpn_disk_gibibytes        = 93
  vpn_image_id              = "image-vpn"
  vpn_user_data             = "example-config"
}

run "system_pool_is_private" {
  command = apply

  assert {
    condition     = length(nebius_compute_v1_instance.system) == 3
    error_message = "The system pool must have three nodes."
  }

  assert {
    condition = alltrue([
      for node in values(nebius_compute_v1_instance.system) :
      node.network_interfaces[0].public_ip_address == null &&
      [for group in node.network_interfaces[0].security_groups : group.id] == ["sg-nodes"]
    ])
    error_message = "System nodes have no public address and are in their own security group."
  }

  assert {
    condition     = toset([for a in values(nebius_vpc_v1_allocation.system) : a.ipv4_private.cidr]) == toset(["10.10.1.11/32", "10.10.1.12/32", "10.10.1.13/32"])
    error_message = "Node addresses must be static."
  }

  assert {
    condition = alltrue([
      for disk in values(nebius_compute_v1_disk.system) :
      disk.type == "NETWORK_SSD_IO_M3" && disk.source_image_id == "image-talos" &&
      disk.disk_encryption.type == "DISK_ENCRYPTION_MANAGED"
    ])
    error_message = "Node disks: encrypted network SSD with the Talos image."
  }
}

run "only_vpn_has_public_address" {
  command = apply

  assert {
    condition = (
      nebius_compute_v1_instance.vpn.network_interfaces[0].public_ip_address.allocation_id == nebius_vpc_v1_allocation.vpn_public.id &&
      [for group in nebius_compute_v1_instance.vpn.network_interfaces[0].security_groups : group.id] == ["sg-vpn"]
    )
    error_message = "The VPN server has its own public address and security group."
  }

  assert {
    condition     = output.vpn_public_address == "203.0.113.10"
    error_message = "The output must contain the public address without a mask."
  }
}

run "rejects_default_security_group" {
  command = plan

  variables {
    system_security_group_ids = []
    vpn_security_group_ids    = []
  }

  expect_failures = [var.system_security_group_ids, var.vpn_security_group_ids]
}

run "rejects_even_system_pool" {
  command = plan

  variables {
    system_node_addresses = ["10.10.1.11", "10.10.1.12"]
  }

  expect_failures = [var.system_node_addresses]
}

run "rejects_gpu_platform" {
  command = plan

  variables {
    system_platform = "gpu-h200-sxm"
  }

  expect_failures = [var.system_platform]
}

run "rejects_disk_size_that_m3_cannot_create" {
  command = plan

  variables {
    system_disk_gibibytes = 100
  }

  expect_failures = [var.system_disk_gibibytes]
}

run "vpn_disk_is_encrypted" {
  command = apply

  assert {
    condition = (
      nebius_compute_v1_disk.vpn.type == "NETWORK_SSD_IO_M3" &&
      nebius_compute_v1_disk.vpn.disk_encryption.type == "DISK_ENCRYPTION_MANAGED"
    )
    error_message = "The VPN disk holds the NetBird databases and keys: it is encrypted."
  }
}

run "rejects_vpn_disk_size_that_m3_cannot_create" {
  command = plan

  variables {
    vpn_disk_gibibytes = 30
  }

  expect_failures = [var.vpn_disk_gibibytes]
}

run "rejects_region_outside_eu" {
  command = plan

  variables {
    region = "us-central1"
  }

  expect_failures = [var.region]
}

run "system_nodes_get_shared_filesystems" {
  command = apply

  variables {
    system_filesystems = { weights = "computefilesystem-e00test" }
  }

  assert {
    condition = alltrue([
      for node in values(nebius_compute_v1_instance.system) :
      [for fs in node.filesystems : "${fs.mount_tag}=${fs.existing_filesystem.id}:${fs.attach_mode}"] == ["weights=computefilesystem-e00test:READ_WRITE"]
    ])
    error_message = "System nodes must get the shared filesystem with a mount tag."
  }

  assert {
    condition     = nebius_compute_v1_instance.vpn.filesystems == null
    error_message = "The VPN server needs no filesystem."
  }
}
