mock_provider "keycloak" {}

variables {
  keycloak_url = "https://sso-admin.example.test"
}

run "protects_master" {
  command = apply

  assert {
    condition     = module.bootstrap.master_browser_flow == "browser-second-factor" && module.bootstrap.master_direct_grant_flow == "no-password-grant"
    error_message = "prod requires the second factor of administrators."
  }
}

run "rejects_plain_http_keycloak" {
  command = plan

  variables {
    keycloak_url = "http://sso-admin.example.test"
  }

  expect_failures = [var.keycloak_url]
}
