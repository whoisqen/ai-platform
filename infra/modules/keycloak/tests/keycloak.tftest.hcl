mock_provider "keycloak" {}

variables {
  realm_name = "example"
  redirect_uris = {
    chat        = ["https://chat.example.test/callback"]
    agent-api   = ["http://127.0.0.1/callback"]
    argocd      = ["https://argocd.example.test/auth/callback"]
    grafana     = ["https://grafana.example.test/login/generic_oauth"]
    night-shift = ["https://workflows.example.test/oauth2/callback"]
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
    condition = (
      keycloak_authentication_bindings.this["platform"].direct_grant_flow == keycloak_authentication_flow.no_password_grant["platform"].alias &&
      keycloak_authentication_execution.deny["platform"].authenticator == "deny-access-authenticator" &&
      keycloak_authentication_execution.deny["platform"].requirement == "REQUIRED"
    )
    error_message = "Password grants are refused for every client of the realm."
  }

  assert {
    condition = alltrue([for name, m in keycloak_openid_group_membership_protocol_mapper.groups : m.claim_name == "groups" && !m.full_path]) && alltrue([
      for name, m in keycloak_openid_audience_protocol_mapper.audience : m.included_client_audience == name
    ]) && length(keycloak_openid_group_membership_protocol_mapper.groups) == 5 && length(keycloak_openid_audience_protocol_mapper.audience) == 5
    error_message = "Every client gets the groups claim and its own audience."
  }

  assert {
    condition = (
      alltrue([for realm in ["platform", "master"] :
        keycloak_authentication_execution.credentials_form[realm].requirement == "REQUIRED" &&
        keycloak_authentication_execution.otp[realm].authenticator == "auth-otp-form" &&
        keycloak_authentication_execution.otp[realm].requirement == "REQUIRED" &&
        keycloak_authentication_bindings.this[realm].browser_flow == "browser-second-factor"
      ])
    )
    error_message = "By default every login, in the master realm too, requires a password and a one-time code."
  }

  assert {
    condition = (
      keycloak_authentication_bindings.this["master"].realm_id == "master" &&
      keycloak_authentication_bindings.this["master"].direct_grant_flow == keycloak_authentication_flow.no_password_grant["master"].alias &&
      keycloak_authentication_execution.deny["master"].authenticator == "deny-access-authenticator"
    )
    error_message = "The administrator of the master realm cannot skip the second factor with a password grant."
  }

  assert {
    condition     = toset(output.access["argocd"]) == toset(["platform-admins"])
    error_message = "Only administrators reach the administration pages."
  }
}

run "second_factor_can_be_turned_off" {
  command = apply

  variables {
    require_second_factor = false
  }

  assert {
    condition = (
      alltrue([for realm in ["platform", "master"] : keycloak_authentication_bindings.this[realm].browser_flow == "browser"]) &&
      keycloak_authentication_bindings.this["master"].direct_grant_flow == "direct grant" &&
      keycloak_authentication_bindings.this["platform"].direct_grant_flow == "no-password-grant"
    )
    error_message = "Without the second factor the master realm keeps its built-in flows; the platform realm still refuses passwords."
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
    }
  }

  expect_failures = [var.redirect_uris]
}
