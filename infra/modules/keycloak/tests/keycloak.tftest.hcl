mock_provider "keycloak" {}

variables {
  realm_name = "example"
  redirect_uris = {
    chat        = ["https://chat.example.test/callback"]
    agent-api   = ["http://127.0.0.1/callback"]
    argocd      = ["https://argocd.example.test/auth/callback"]
    grafana     = ["https://grafana.example.test/login/generic_oauth"]
    night-shift = ["https://workflows.example.test/oauth2/callback"]
    kubectl     = ["http://localhost:8000"]
    netbird     = ["https://vpn.example.test/oauth2/callback"]
  }
}

run "groups_tokens_and_clients" {
  command = apply

  assert {
    condition     = toset(keys(keycloak_group.this)) == toset(["developers", "product", "support", "sales", "marketing", "hr", "accounting", "management", "gpu-operators", "platform-admins"])
    error_message = "The realm needs exactly the groups of the contract."
  }

  assert {
    condition     = keycloak_realm.this.access_token_lifespan == "15m" && !keycloak_realm.this.registration_allowed && !keycloak_realm.this.reset_password_allowed
    error_message = "Access tokens live 15 minutes; nobody registers or resets a password."
  }

  assert {
    condition = alltrue([for c in keycloak_openid_client.this :
      !c.direct_access_grants_enabled && !c.implicit_flow_enabled && !c.service_accounts_enabled &&
      !c.full_scope_allowed && c.pkce_code_challenge_method == "S256"
    ])
    error_message = "Only the authorization code flow with PKCE is allowed."
  }

  assert {
    condition     = output.browser_flow == "browser-second-factor" && output.direct_grant_flow == "no-password-grant"
    error_message = "By default the login requires a one-time code and password grants are refused."
  }

  assert {
    condition     = toset(output.access["argocd"]) == toset(["platform-admins"])
    error_message = "Only administrators reach the administration pages."
  }
}

run "cluster_and_vpn_clients" {
  command = apply

  assert {
    condition = (
      keycloak_openid_client.this["kubectl"].access_type == "PUBLIC" &&
      keycloak_openid_client.this["netbird"].access_type == "CONFIDENTIAL" &&
      toset(output.access["kubectl"]) == toset(["platform-admins"])
    )
    error_message = "kubectl is a public client of administrators, NetBird keeps a secret."
  }
}

run "second_factor_can_be_turned_off" {
  command = apply

  variables {
    require_second_factor = false
  }

  assert {
    condition     = output.browser_flow == "browser" && output.direct_grant_flow == "no-password-grant"
    error_message = "Without the second factor the built-in browser flow is used; password grants stay refused."
  }
}

run "every_service_needs_redirect_uris" {
  command = plan

  variables {
    redirect_uris = { chat = ["https://chat.example.test/callback"] }
  }

  expect_failures = [var.redirect_uris]
}

run "wildcard_redirects_are_refused" {
  command = plan

  variables {
    redirect_uris = {
      chat        = ["*"]
      agent-api   = ["http://127.0.0.1/callback"]
      argocd      = ["https://argocd.example.test/auth/callback"]
      grafana     = ["https://grafana.example.test/login/generic_oauth"]
      night-shift = ["https://workflows.example.test/oauth2/callback"]
      kubectl     = ["http://localhost:8000"]
      netbird     = ["https://vpn.example.test/oauth2/callback"]
    }
  }

  expect_failures = [var.redirect_uris]
}

run "wildcard_host_is_refused" {
  command = plan

  variables {
    redirect_uris = {
      chat        = ["https://*"]
      agent-api   = ["http://127.0.0.1/callback"]
      argocd      = ["https://argocd.example.test/auth/callback"]
      grafana     = ["https://grafana.example.test/login/generic_oauth"]
      night-shift = ["https://workflows.example.test/oauth2/callback"]
      kubectl     = ["http://localhost:8000"]
      netbird     = ["https://vpn.example.test/oauth2/callback"]
    }
  }

  expect_failures = [var.redirect_uris]
}

run "wildcard_path_is_refused" {
  command = plan

  variables {
    redirect_uris = {
      chat        = ["https://chat.example.test/*"]
      agent-api   = ["http://127.0.0.1/callback"]
      argocd      = ["https://argocd.example.test/auth/callback"]
      grafana     = ["https://grafana.example.test/login/generic_oauth"]
      night-shift = ["https://workflows.example.test/oauth2/callback"]
      kubectl     = ["http://localhost:8000"]
      netbird     = ["https://vpn.example.test/oauth2/callback"]
    }
  }

  expect_failures = [var.redirect_uris]
}

run "wildcard_subdomain_is_refused" {
  command = plan

  variables {
    redirect_uris = {
      chat        = ["https://*.example.test/callback"]
      agent-api   = ["http://127.0.0.1/callback"]
      argocd      = ["https://argocd.example.test/auth/callback"]
      grafana     = ["https://grafana.example.test/login/generic_oauth"]
      night-shift = ["https://workflows.example.test/oauth2/callback"]
      kubectl     = ["http://localhost:8000"]
      netbird     = ["https://vpn.example.test/oauth2/callback"]
    }
  }

  expect_failures = [var.redirect_uris]
}

run "wildcard_every_is_refused" {
  command = plan

  variables {
    redirect_uris = {
      chat        = ["+"]
      agent-api   = ["http://127.0.0.1/callback"]
      argocd      = ["https://argocd.example.test/auth/callback"]
      grafana     = ["https://grafana.example.test/login/generic_oauth"]
      night-shift = ["https://workflows.example.test/oauth2/callback"]
      kubectl     = ["http://localhost:8000"]
      netbird     = ["https://vpn.example.test/oauth2/callback"]
    }
  }

  expect_failures = [var.redirect_uris]
}
