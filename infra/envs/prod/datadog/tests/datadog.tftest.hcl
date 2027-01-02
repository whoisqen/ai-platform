mock_provider "datadog" {
  mock_resource "datadog_monitor" {
    defaults = {
      id = "1001"
    }
  }
}

variables {
  notification_targets = ["@oncall-example"]
  jira_targets         = ["@jira-EXAMPLE"]
}

run "monitors_are_created" {
  command = apply

  assert {
    condition     = length(output.monitors) > 0
    error_message = "The root creates the monitors."
  }
}

run "rejects_site_outside_eu" {
  command = plan

  variables {
    api_url = "https://api.datadoghq.com/"
  }

  expect_failures = [var.api_url]
}
