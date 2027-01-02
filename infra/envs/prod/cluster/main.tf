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

  backup_writer_group_id     = module.iam.group_ids["backup-writer"]
  audit_writer_group_id      = module.iam.group_ids["audit-archiver"]
  access_log_writer_group_id = module.iam.group_ids["access-log-writer"]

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
  vpn_user_data             = var.netbird == null ? var.vpn_user_data : module.netbird[0].user_data
}

# VPN server configuration; without netbird values it comes from vpn_user_data.
module "netbird" {
  source = "../../../modules/netbird"
  count  = var.netbird == null ? 0 : 1

  domain              = var.netbird.domain
  acme_email          = var.netbird.acme_email
  admin_email         = var.netbird.admin_email
  admin_password_hash = var.netbird_secrets.admin_password_hash

  secrets = {
    store_encryption_key = var.netbird_secrets.store_encryption_key
    relay_secret         = var.netbird_secrets.relay_secret
    session_cookie_key   = var.netbird_secrets.session_cookie_key
    backup_passphrase    = var.netbird_secrets.backup_passphrase
  }

  # the key of the backup-writer account: it uploads copies and cannot delete them
  backup = {
    region            = var.backup_region
    bucket            = module.storage.backup_bucket.name
    access_key_id     = var.netbird_secrets.backup_access_key_id
    secret_access_key = var.netbird_secrets.backup_secret_access_key
  }

  restore          = var.netbird_restore
  router_setup_key = var.netbird_router_setup_key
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
    # No project grants: the upload right comes only from the access log bucket policy.
    access-log-writer = {
      description = "Uploads the access log of the model gateway."
      grants      = []
    }
    # No project grants: rights under audit/ come only from the backup bucket policy.
    audit-archiver = {
      description = "Archives the action log of the coding agent."
      grants      = []
    }
    langfuse = {
      description = "Stores traces and uploads of Langfuse."
      grants      = [{ resource_id = module.storage.langfuse_bucket.id, role = "storage.object-editor" }]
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
