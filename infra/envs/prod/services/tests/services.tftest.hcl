mock_provider "keycloak" {}

variables {
  keycloak_url = "https://sso-admin.example.test"
  redirect_uris = {
    chat        = ["https://chat.example.test/oauth/openid/callback"]
    agent-api   = ["http://127.0.0.1:8765/callback"]
    argocd      = ["https://argocd.example.test/auth/callback"]
    grafana     = ["https://grafana.example.test/login/generic_oauth"]
    night-shift = ["https://workflows.example.test/oauth2/callback"]
    kubectl     = ["http://localhost:8000", "http://localhost:18000"]
    netbird     = ["https://vpn.example.test/oauth2/callback"]
  }
  adopt_realm    = false
  state_bucket   = "test-state"
  state_key      = "test/cluster.tfstate"
  state_region   = "eu-north1"
  state_endpoint = "https://storage.eu-north1.nebius.cloud"
}

override_data {
  target = data.terraform_remote_state.cluster
  values = {
    outputs = {
      region                = "eu-north1"
      gpu_platform          = "gpu-h200-sxm"
      gpu_preset            = "8gpu-128vcpu-1600gb"
      subnet_id             = "vpcsubnet-e00test"
      weights_filesystem_id = "computefilesystem-e00test"
    }
  }
}

run "reads_only_cluster_outputs" {
  command = apply

  assert {
    condition     = output.cluster.gpu_platform == "gpu-h200-sxm" && output.cluster.weights_filesystem_id == "computefilesystem-e00test"
    error_message = "services takes values from the cluster state outputs."
  }
}

run "second_factor_is_mandatory" {
  command = apply

  assert {
    condition     = module.keycloak.browser_flow == "browser-second-factor" && module.keycloak.direct_grant_flow == "no-password-grant"
    error_message = "prod requires the second factor and refuses password grants."
  }
}

run "rejects_plain_http_keycloak" {
  command = plan

  variables {
    keycloak_url = "http://sso-admin.example.test"
  }

  expect_failures = [var.keycloak_url]
}

run "rejects_plain_http_endpoint" {
  command = plan

  variables {
    state_endpoint = "http://storage.example.invalid"
  }

  expect_failures = [var.state_endpoint]
}
