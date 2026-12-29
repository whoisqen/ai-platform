mock_provider "netbird" {
  mock_data "netbird_policy" {
    defaults = {
      enabled = false
    }
  }
}

# Invented values: nothing here opens a real system.
variables {
  domain              = "vpn.example.com"
  acme_email          = "ops@example.com"
  admin_email         = "admin@example.com"
  admin_password_hash = "$2y$12$aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
  secrets = {
    store_encryption_key = "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA="
    relay_secret         = "example-relay-secret-example-relay"
    session_cookie_key   = "00000000000000000000000000000000"
  }
  backup = {
    region            = "eu-west1"
    bucket            = "example-backup"
    access_key_id     = "example-writer"
    secret_access_key = "example-writer-secret"
  }

  routed_cidr = "10.10.1.0/24"
  oidc = {
    issuer        = "https://auth.example.com/realms/platform"
    client_id     = "netbird"
    client_secret = "example-client-secret"
  }
  minimum_versions = {
    netbird = "0.86.1"
    linux   = "6.8.0"
    windows = "10.0.22631"
    darwin  = "15.0"
    ios     = "18.0"
    android = "15"
  }
  device_processes = [{ linux_path = "/usr/bin/example-agent" }]
}

run "server_is_built_from_code" {
  command = plan

  assert {
    condition     = startswith(nonsensitive(output.user_data), "#cloud-config\n")
    error_message = "The output must be cloud-init user data."
  }

  assert {
    condition = alltrue([
      for service in values(yamldecode([for f in yamldecode(nonsensitive(output.user_data)).write_files : f.content if f.path == "/etc/netbird/compose.yaml"][0]).services) :
      can(regex("^docker\\.io/[a-z/-]+@sha256:[0-9a-f]{64}$", service.image))
    ])
    error_message = "Every image is pinned by digest."
  }

  assert {
    condition = toset(flatten([
      for service in values(yamldecode([for f in yamldecode(nonsensitive(output.user_data)).write_files : f.content if f.path == "/etc/netbird/compose.yaml"][0]).services) :
      try(service.ports, [])
    ])) == toset(["443:443", "3478:3478/udp"])
    error_message = "Only the ports of the VPN security group are published."
  }

  assert {
    condition     = !strcontains(nonsensitive(output.user_data), "docker.sock") && !strcontains(nonsensitive(output.user_data), "netbird-router")
    error_message = "No access to the Docker socket, and no routing peer without a setup key."
  }

  assert {
    condition = (
      yamldecode([for f in yamldecode(nonsensitive(output.user_data)).write_files : f.content if f.path == "/etc/netbird/config.yaml"][0]).server.disableAnonymousMetrics &&
      yamldecode([for f in yamldecode(nonsensitive(output.user_data)).write_files : f.content if f.path == "/etc/netbird/config.yaml"][0]).server.store.encryptionKey == "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=" &&
      yamldecode([for f in yamldecode(nonsensitive(output.user_data)).write_files : f.content if f.path == "/etc/netbird/config.yaml"][0]).server.auth.owner.email == "admin@example.com"
    )
    error_message = "No metrics leave, the datastore key comes from outside and the first user is not up for grabs."
  }

  assert {
    condition     = yamldecode([for f in yamldecode(nonsensitive(output.user_data)).write_files : f.content if f.path == "/etc/netbird/compose.yaml"][0]).services["netbird-server"].environment.NB_DISABLE_GEOLOCATION == "true"
    error_message = "The server must start without downloading a geolocation database."
  }

  assert {
    condition = (
      strcontains([for f in yamldecode(nonsensitive(output.user_data)).write_files : f.content if f.path == "/etc/systemd/system/netbird-backup.timer"][0], "OnCalendar=*-*-* 00/6:00:00 UTC") &&
      strcontains([for f in yamldecode(nonsensitive(output.user_data)).write_files : f.content if f.path == "/etc/netbird/rclone.env"][0], "storage.eu-west1.nebius.cloud")
    )
    error_message = "The database is copied to S3 in the EU every 6 hours."
  }

  assert {
    condition     = length([for f in yamldecode(nonsensitive(output.user_data)).write_files : f.path if f.path == "/etc/netbird/restore.env"]) == 0
    error_message = "The server holds no key that reads copies unless a restore was asked for."
  }

  assert {
    condition     = alltrue([for f in yamldecode(nonsensitive(output.user_data)).write_files : f.permissions == "0600" if endswith(f.path, ".env") || endswith(f.path, "config.yaml") || endswith(f.path, "passphrase")])
    error_message = "Files with secrets are readable by root only."
  }
}

run "restores_and_routes_when_asked" {
  command = plan

  variables {
    restore          = { access_key_id = "example-reader", secret_access_key = "example-reader-secret" }
    router_setup_key = "00000000-0000-0000-0000-000000000000"
  }

  assert {
    condition = (
      length([for f in yamldecode(nonsensitive(output.user_data)).write_files : f.path if f.path == "/etc/netbird/restore.env"]) == 1 &&
      contains(keys(yamldecode([for f in yamldecode(nonsensitive(output.user_data)).write_files : f.content if f.path == "/etc/netbird/compose.yaml"][0]).services), "netbird-router")
    )
    error_message = "A read key and a setup key add the restore and the routing peer."
  }
}

run "rejects_plain_password" {
  command = plan

  variables {
    admin_password_hash = "no-hash"
  }

  expect_failures = [var.admin_password_hash]
}

run "rejects_short_datastore_key" {
  command = plan

  variables {
    secrets = {
      store_encryption_key = "short"
      relay_secret         = "example-relay-secret-example-relay"
      session_cookie_key   = "00000000000000000000000000000000"
    }
  }

  expect_failures = [var.secrets]
}

run "rejects_backup_outside_eu" {
  command = plan

  variables {
    backup = {
      region            = "us-central1"
      bucket            = "example-backup"
      access_key_id     = "example-writer"
      secret_access_key = "example-writer-secret"
    }
  }

  expect_failures = [var.backup]
}

run "access_is_limited_to_the_cluster" {
  command = apply

  module {
    source = "./rules"
  }

  assert {
    condition = alltrue([
      for name in regexall("\\| `([a-z-]+)` \\|", file("${path.module}/../../../../specs/003-identity-security/contracts/groups.md")) :
      contains(netbird_account_settings.this.jwt_allow_groups, name[0])
    ]) && length(netbird_account_settings.this.jwt_allow_groups) == 10
    error_message = "Only the groups of the contract may join."
  }

  assert {
    condition = (
      toset(netbird_policy.staff.rule[0].ports) == toset(["443"]) &&
      netbird_policy.staff.rule[0].protocol == "tcp" &&
      netbird_policy.staff.rule[0].bidirectional == false &&
      netbird_policy.staff.rule[0].destinations == tolist([netbird_group.cluster.id]) &&
      length(netbird_policy.admins) == 0
    )
    error_message = "Staff reach HTTPS of the cluster and nothing else."
  }

  assert {
    condition     = netbird_policy.staff.source_posture_checks == tolist([netbird_posture_check.verified_device.id])
    error_message = "An unverified device is denied."
  }

  assert {
    condition     = netbird_policy.default.name == "Default" && netbird_policy.default.enabled == false && netbird_policy.default.rule[0].enabled == false
    error_message = "The allow-all policy of NetBird is switched off."
  }

  assert {
    condition     = netbird_network_resource.cluster.address == "10.10.1.0/24"
    error_message = "Only the node subnet is routed."
  }
}

run "admins_get_the_api_ports" {
  command = apply

  module {
    source = "./rules"
  }

  variables {
    admins_group_exists = true
  }

  assert {
    condition     = toset(netbird_policy.admins[0].rule[0].ports) == toset(["443", "6443", "50000"]) && netbird_policy.admins[0].source_posture_checks == tolist([netbird_posture_check.verified_device.id])
    error_message = "Only platform-admins reach the Kubernetes and Talos APIs."
  }
}

run "rejects_no_device_check" {
  command = plan

  module {
    source = "./rules"
  }

  variables {
    device_processes = []
  }

  expect_failures = [var.device_processes]
}
