# Читає правила Prometheus, щоб тест звіряв із ними монітори Datadog.
locals {
  dir = "${path.module}/../../../../../observability/alerts"

  rules = flatten([
    for file in fileset(local.dir, "*.yaml") : [
      for group in yamldecode(file("${local.dir}/${file}")).groups : [
        for rule in group.rules : rule if can(rule.alert)
      ]
    ]
  ])

  # новий алерт без шаблону порогу тут навмисно ламає тест
  threshold_patterns = {
    "service.up"              = "\\) == (\\d+)"
    "backup.job_last_success" = "> (\\d+)"
    "gpu.idle_at_night"       = "gpu:utilization:ratio\\) == (\\d+)"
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
