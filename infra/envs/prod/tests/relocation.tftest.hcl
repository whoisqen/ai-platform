# Relocation of prod to another EU location with H200 (009 T009); values only, no module code changes (FR-003).
# Run from the cluster root: tofu -chdir=infra/envs/prod/cluster test -test-directory=../tests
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

# The target location: eu-north1 and eu-west1 are the regions of gpu-h200-sxm in serving/prices.yaml.
variables {
  name                  = "test"
  project_id            = "project-e00test"
  backup_project_id     = "project-e00backup"
  region                = "eu-north1"
  backup_region         = "eu-west1"
  cidr                  = "10.10.0.0/16"
  subnet_cidr           = "10.10.1.0/24"
  domain_name           = "test.internal."
  system_node_addresses = ["10.10.1.11", "10.10.1.12", "10.10.1.13"]
  system_platform       = "cpu-d3"
  system_preset         = "8vcpu-32gb"
  system_disk_gibibytes = 93
  talos_image_id        = "image-talos-target"
  system_user_data      = "example-config"
  vpn_platform          = "cpu-d3"
  vpn_preset            = "2vcpu-8gb"
  vpn_disk_gibibytes    = 93
  vpn_image_id          = "image-vpn-target"
  vpn_user_data         = "example-config"
  weights_gibibytes     = 1024
  gpu_platform          = "gpu-h200-sxm"
  gpu_preset            = "8gpu-128vcpu-1600gb"
}

run "plan_in_eu_north1_with_h200" {
  command = plan

  assert {
    condition     = output.region == "eu-north1" && output.gpu_platform == "gpu-h200-sxm" && output.gpu_preset == "8gpu-128vcpu-1600gb"
    error_message = "The plan takes the target location and GPU type from variables."
  }
}

run "plan_in_eu_west1_with_h200" {
  command = plan

  variables {
    region        = "eu-west1"
    backup_region = "eu-north1"
  }

  assert {
    condition     = output.region == "eu-west1" && output.gpu_platform == "gpu-h200-sxm"
    error_message = "The second H200 region needs only other values."
  }
}

# Outputs do not show where servers land, so the module that creates them is checked directly.
run "servers_follow_the_region" {
  command = plan

  module {
    source = "../../../modules/nodes"
  }

  variables {
    region                    = "eu-west1"
    subnet_id                 = "vpcsubnet-e00test"
    system_security_group_ids = ["vpcsecuritygroup-e00nodes"]
    vpn_security_group_ids    = ["vpcsecuritygroup-e00vpn"]
  }

  assert {
    condition = (
      alltrue([for node in nebius_compute_v1_instance.system : node.region == "eu-west1"]) &&
      alltrue([for disk in nebius_compute_v1_disk.system : disk.region == "eu-west1"]) &&
      nebius_compute_v1_instance.vpn.region == "eu-west1" &&
      nebius_compute_v1_disk.vpn.region == "eu-west1"
    )
    error_message = "Every server and disk is created in the target region."
  }
}

run "rejects_a_location_outside_the_eu" {
  command = plan

  variables {
    region = "uk-south2"
  }

  expect_failures = [var.region]
}
