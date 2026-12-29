mock_provider "keycloak" {}

run "test_users_get_their_groups" {
  command = apply

  assert {
    condition     = length(keycloak_user.test) == 11 && length(keycloak_user_groups.test["test-nogroup"].group_ids) == 0
    error_message = "One user per group and one without a group."
  }

  assert {
    condition     = alltrue([for name, m in keycloak_user_groups.test : length(m.group_ids) == 1 if name != "test-nogroup"])
    error_message = "Every other test user is in exactly one group."
  }

  assert {
    condition     = alltrue([for user in keycloak_user.test : length(user.initial_password) == 0 && endswith(user.email, "@example.test")])
    error_message = "Test users are fictional and have no password in the code."
  }
}
