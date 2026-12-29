# NetBird rules (003 T021). Groups come from the login token, see contracts/groups.md.
locals {
  groups = [
    "developers", "product", "support", "sales", "marketing",
    "hr", "accounting", "management", "gpu-operators", "platform-admins",
  ]
}

resource "netbird_identity_provider" "company" {
  name          = "company"
  type          = "oidc"
  issuer        = var.oidc.issuer
  client_id     = var.oidc.client_id
  client_secret = var.oidc.client_secret
}

resource "netbird_account_settings" "this" {
  jwt_groups_enabled            = true
  jwt_groups_claim_name         = "groups"
  jwt_allow_groups              = local.groups
  groups_propagation_enabled    = true
  peer_login_expiration_enabled = true
  peer_login_expiration         = 43200
  network_traffic_logs_enabled  = false
}

resource "netbird_group" "router" {
  name = "routers"
}

resource "netbird_group" "cluster" {
  name = "cluster"
}

# NetBird creates this one itself, with every peer.
data "netbird_group" "all" {
  name = "All"
}

# JWT users are never added to a group made through the API, so this one is only read.
data "netbird_group" "admins" {
  count = var.admins_group_exists ? 1 : 0

  name = "platform-admins"
}

resource "netbird_network" "cluster" {
  name = "cluster"
}

resource "netbird_network_resource" "cluster" {
  network_id = netbird_network.cluster.id
  name       = "nodes"
  address    = var.routed_cidr
  groups     = [netbird_group.cluster.id]
}

resource "netbird_network_router" "cluster" {
  network_id  = netbird_network.cluster.id
  peer_groups = [netbird_group.router.id]
  masquerade  = true
}

# The key lies in the user data of the server: it joins one peer within a week. New server: replace it (README).
resource "netbird_setup_key" "router" {
  name           = "vpn-router"
  type           = "one-off"
  usage_limit    = 1
  expiry_seconds = 604800
  auto_groups    = [netbird_group.router.id]
}

resource "netbird_posture_check" "verified_device" {
  name = "verified-device"

  netbird_version_check {
    min_version = var.minimum_versions.netbird
  }

  os_version_check {
    android_min_version        = var.minimum_versions.android
    darwin_min_version         = var.minimum_versions.darwin
    ios_min_version            = var.minimum_versions.ios
    linux_min_kernel_version   = var.minimum_versions.linux
    windows_min_kernel_version = var.minimum_versions.windows
  }

  dynamic "process_check" {
    for_each = var.device_processes
    content {
      linux_path   = process_check.value.linux_path
      mac_path     = process_check.value.mac_path
      windows_path = process_check.value.windows_path
    }
  }
}

# NetBird starts with an allow-all policy: import it (README) and keep it off.
resource "netbird_policy" "default" {
  name    = "Default"
  enabled = false

  rule {
    name          = "Default"
    action        = "accept"
    bidirectional = true
    enabled       = false
    protocol      = "all"
    sources       = [data.netbird_group.all.id]
    destinations  = [data.netbird_group.all.id]
  }
}

resource "netbird_policy" "staff" {
  name                  = "staff-to-cluster"
  enabled               = true
  source_posture_checks = [netbird_posture_check.verified_device.id]

  rule {
    name          = "https"
    action        = "accept"
    bidirectional = false
    enabled       = true
    protocol      = "tcp"
    ports         = ["443"]
    sources       = [data.netbird_group.all.id]
    destinations  = [netbird_group.cluster.id]
  }
}

resource "netbird_policy" "admins" {
  count = var.admins_group_exists ? 1 : 0

  name                  = "admins-to-apis"
  enabled               = true
  source_posture_checks = [netbird_posture_check.verified_device.id]

  rule {
    name          = "apis"
    action        = "accept"
    bidirectional = false
    enabled       = true
    protocol      = "tcp"
    ports         = ["443", "6443", "50000"]
    sources       = [data.netbird_group.admins[0].id]
    destinations  = [netbird_group.cluster.id]
  }
}

# Fails the apply while the allow-all policy stays on. depends_on delays the read until a first import is applied;
# without the import there are two policies named Default, which the provider refuses to read.
data "netbird_policy" "default" {
  name       = "Default"
  depends_on = [netbird_policy.default]

  lifecycle {
    postcondition {
      condition     = !self.enabled
      error_message = "The Default policy of NetBird allows everything: import it as in the README."
    }
  }
}
