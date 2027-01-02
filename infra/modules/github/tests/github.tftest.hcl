mock_provider "github" {}

variables {
  repository = "example-repo"
}

run "main_is_protected" {
  command = apply

  assert {
    condition = (
      github_repository_ruleset.main.repository == "example-repo" &&
      github_repository_ruleset.main.target == "branch" &&
      github_repository_ruleset.main.enforcement == "active" &&
      toset(github_repository_ruleset.main.conditions[0].ref_name[0].include) == toset(["refs/heads/main"]) &&
      length(github_repository_ruleset.main.conditions[0].ref_name[0].exclude) == 0
    )
    error_message = "An active ruleset must cover exactly the main branch."
  }

  assert {
    condition     = length(github_repository_ruleset.main.bypass_actors) == 0
    error_message = "Nobody may bypass the protection."
  }

  assert {
    condition = (
      github_repository_ruleset.main.rules[0].deletion &&
      github_repository_ruleset.main.rules[0].non_fast_forward
    )
    error_message = "Deleting and force pushing main must be blocked."
  }

  assert {
    condition = (
      length(github_repository_ruleset.main.rules[0].pull_request) == 1 &&
      github_repository_ruleset.main.rules[0].pull_request[0].required_approving_review_count == 0 &&
      !github_repository_ruleset.main.rules[0].pull_request[0].require_code_owner_review
    )
    error_message = "Changes go through a pull request; the sole maintainer cannot approve own pull requests."
  }

  assert {
    condition = (
      toset([for c in github_repository_ruleset.main.rules[0].required_status_checks[0].required_check : c.context]) == toset(["checks", "infra", "manifests", "models", "secrets"]) &&
      alltrue([for c in github_repository_ruleset.main.rules[0].required_status_checks[0].required_check : c.integration_id == 15368]) &&
      github_repository_ruleset.main.rules[0].required_status_checks[0].strict_required_status_checks_policy
    )
    error_message = "The checks of GitHub Actions must pass on an up-to-date branch."
  }
}

# A renamed, filtered or conditional job would leave every pull request pending or unchecked.
run "required_checks_exist_in_workflows" {
  command = plan

  assert {
    condition = alltrue([
      for context in var.required_checks : length(flatten([
        for workflow in [
          for name in fileset("${path.module}/../../../.github/workflows", "*.yml") :
          yamldecode(file("${path.module}/../../../.github/workflows/${name}"))
          ] : [
          for id, job in workflow.jobs : id
          if try(job.name, id) == context && !can(job.strategy) && ((!can(job["if"]) && !can(job.needs)) || (try(job["if"], "") == "always()" && can(job.needs)))
        ]
        # yamldecode reads the "on" key as the YAML 1.1 boolean "true".
        if can(try(workflow["true"], workflow["on"]).pull_request) && alltrue([
          for filter in ["paths", "paths-ignore", "branches", "branches-ignore", "types"] :
          !can(try(workflow["true"], workflow["on"]).pull_request[filter])
        ])
      ])) == 1
    ])
    error_message = "Every required check must be one always-running job of exactly one workflow that runs on all pull requests."
  }
}

run "approvals_can_be_required" {
  command = plan

  variables {
    required_approvals = 1
  }

  assert {
    condition     = github_repository_ruleset.main.rules[0].pull_request[0].required_approving_review_count == 1
    error_message = "The number of approvals must follow the variable."
  }
}

run "rejects_empty_checks" {
  command = plan

  variables {
    required_checks = []
  }

  expect_failures = [var.required_checks]
}
