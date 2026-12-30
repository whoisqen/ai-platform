module "network" {
  source = "../../../modules/network"

  project_id  = var.project_id
  region      = var.region
  name        = var.name
  cidr        = var.cidr
  subnet_cidr = var.subnet_cidr

  temporary_admin_access = var.temporary_admin_access
}

module "storage" {
  source = "../../../modules/storage"

  project_id        = var.project_id
  region            = var.region
  backup_project_id = var.backup_project_id
  backup_region     = var.backup_region
  name              = var.name
  weights_gibibytes = var.weights_gibibytes

  backup_writer_group_id = module.iam.group_ids["backup-writer"]

  state_replication         = var.state_replication
  state_replication_secrets = var.state_replication_secrets
}

module "nodes" {
  source = "../../../modules/nodes"

  project_id                = var.project_id
  region                    = var.region
  name                      = var.name
  subnet_id                 = module.network.subnet_id
  system_security_group_ids = [module.network.nodes_security_group_id]
  vpn_security_group_ids    = [module.network.vpn_security_group_id]
  system_node_addresses     = var.system_node_addresses
  system_platform           = var.system_platform
  system_preset             = var.system_preset
  system_disk_gibibytes     = var.system_disk_gibibytes
  talos_image_id            = var.talos_image_id
  system_user_data          = var.system_user_data
  system_filesystems        = { weights = module.storage.weights_filesystem_id }
  vpn_platform              = var.vpn_platform
  vpn_preset                = var.vpn_preset
  vpn_disk_gibibytes        = var.vpn_disk_gibibytes
  vpn_image_id              = var.vpn_image_id
  vpn_user_data             = var.vpn_user_data
}

module "dns" {
  source = "../../../modules/dns"

  project_id  = var.project_id
  region      = var.region
  name        = var.name
  network_id  = module.network.network_id
  domain_name = var.domain_name
  records     = var.dns_records
}

# Access keys are created manually; only the accounts and their permissions are here.
module "iam" {
  source = "../../../modules/iam"

  project_id = var.project_id
  name       = var.name
  service_accounts = {
    autoscaler = {
      description = "Cluster Autoscaler adapter: creates and deletes GPU servers."
      grants      = [{ resource_id = var.project_id, role = "editor" }]
    }
    # No project grants: the upload right comes only from the backup bucket policy (004 FR-008).
    backup-writer = {
      description = "Writes database backups; cannot delete them."
      grants      = []
    }
    state-transfer = {
      description = "Copies OpenTofu state to the replica bucket."
      grants = [
        { resource_id = module.storage.state_bucket.id, role = "storage.viewer" },
        { resource_id = module.storage.state_replica_bucket.id, role = "storage.object-editor" },
      ]
    }
  }
}
