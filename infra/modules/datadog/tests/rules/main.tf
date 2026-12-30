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
  # one alert name may carry a rule per client, then the client is part of the key
  keyed = { for rule in local.rules : join("/", compact([rule.alert, try(rule.labels.client, "")])) => rule }

  threshold_patterns = {
    "service.up"              = "\\) == (\\d+)"
    "backup.job_last_success" = "> (\\d+)"
    "gpu.idle_at_night"       = "gpu:utilization:ratio\\) == (\\d+)"
    "scale.model_not_ready"   = "\\) == (\\d+)"
    "model.waiting"           = "> (\\d+)"
    "model.cache_hit_ratio"   = "\\) < ([0-9.]+)"
  }

  expr = { for key, rule in local.keyed : key => rule.expr }
}

output "names" {
  value = toset([for rule in local.rules : rule.alert])
}

output "thresholds" {
  value = {
    for name, expr in local.expr :
    name => one(distinct(flatten(regexall(local.threshold_patterns[split("/", name)[0]], expr))))
  }
}

output "windows" {
  value = { for key, rule in local.keyed : key => rule["for"] }
}

output "runbooks" {
  value = { for key, rule in local.keyed : key => rule.annotations.runbook_url }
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
