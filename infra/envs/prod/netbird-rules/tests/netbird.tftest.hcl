mock_provider "netbird" {
  mock_data "netbird_policy" {
    defaults = {
      enabled = false
    }
  }
}

variables {
  management_url = "https://vpn.example.test"
  routed_cidr    = "10.10.1.0/24"
  oidc = {
    issuer        = "https://sso.example.test/realms/platform"
    client_id     = "netbird"
    client_secret = "example-secret"
  }
  minimum_versions = { netbird = "0.86.0", linux = "6.8", windows = "10.0.19045", darwin = "14.0", ios = "17.0", android = "14" }
  device_processes = [{ linux_path = "/usr/bin/example-agent" }]
  adopt_default    = false
}

run "staff_reach_the_cluster" {
  command = apply

  assert {
    condition     = output.router_setup_key != null
    error_message = "The root returns the setup key of the routing peer."
  }
}

run "rejects_plain_http" {
  command = plan

  variables {
    management_url = "http://vpn.example.test"
  }

  expect_failures = [var.management_url]
}
