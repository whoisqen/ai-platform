# Reads Prometheus rules so that the test can compare Datadog monitors with them.
locals {
  dir = "${path.module}/../../../../../observability/alerts"

  rules = flatten([
    for file in fileset(local.dir, "*.yaml") : [
      for group in yamldecode(file("${local.dir}/${file}")).groups : [
        for rule in group.rules : rule if can(rule.alert)
      ]
    ]
  ])

  # a new alert without a threshold pattern deliberately breaks the test here
  threshold_patterns = {
    "service.up"              = "\\) == (\\d+)"
    "backup.job_last_success" = "> (\\d+)"
    "gpu.idle_at_night"       = "gpu:utilization:ratio\\) == (\\d+)"
    "scale.model_not_ready"   = "\\) == (\\d+)"
    "model.waiting"           = "> (\\d+)"
  }

  expr = { for rule in local.rules : rule.alert => rule.expr }
}

output "names" {
  value = toset([for rule in local.rules : rule.alert])
}

output "thresholds" {
  value = {
    for name, expr in local.expr :
    name => one(distinct(flatten(regexall(local.threshold_patterns[name], expr))))
  }
}

output "windows" {
  value = { for rule in local.rules : rule.alert => rule["for"] }
}

output "runbooks" {
  value = { for rule in local.rules : rule.alert => rule.annotations.runbook_url }
}

output "day_hours" {
  value = {
    start = tonumber(regex("hour\\(kyiv:timestamp_seconds\\) < (\\d+)", local.expr["gpu.idle_at_night"])[0])
    end   = tonumber(regex("hour\\(kyiv:timestamp_seconds\\) >= (\\d+)", local.expr["gpu.idle_at_night"])[0])
  }
}

terraform {
  required_providers {
    datadog = {
      source  = "datadog/datadog"
      version = "4.35.0"
    }
  }
}

variable "monitors" {
  type    = any
  default = {}
}

variable "gpu_downtime" {
  type    = any
  default = null
}
