mock_provider "github" {}

variables {
  repository = "example-repo"
}

run "main_branch_is_protected" {
  command = apply

  assert {
    condition     = output.ruleset_id != null
    error_message = "The root creates the ruleset of main."
  }
}
