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

  # one alert name may carry a rule per client, then the client is part of the key
  keyed = { for rule in local.rules : join("/", compact([rule.alert, try(rule.labels.client, "")])) => rule }

  # each pattern captures operator and threshold; a new alert without a pattern deliberately breaks the test here
  threshold_patterns = {
    "service.up"                     = "\\) (==) (\\d+)"
    "backup.job_last_success"        = "(>) (\\d+)"
    "gpu.idle_at_night"              = "gpu:utilization:ratio\\) (==) (\\d+)"
    "scale.model_not_ready"          = "\\) (==) (\\d+)"
    "scale.second_replica_not_ready" = "\\}\\) (<) (\\d+)"
    "model.waiting"                  = "(>) (\\d+)"
    "index.lag"                      = "(>) (\\d+)"
    "index.mismatch"                 = "(>) ([0-9.]+)"
    "model.cache_hit_ratio"          = "\\) (<) ([0-9.]+)"
    "cost.budget_50"                 = "month_usd (>=) (\\d+)"
    "cost.budget_80"                 = "month_usd (>=) (\\d+)"
    "cost.budget_100"                = "month_usd (>=) (\\d+)"
    "cost.forecast"                  = "month_forecast_usd (>) (\\d+)"
    "cost.deepseek_day"              = "deepseek_day_usd (>) (\\d+)"
    "cost.pool_off_schedule"         = "\\} (>) (\\d+)"
  }

  expr = { for key, rule in local.keyed : key => rule.expr }
}

output "names" {
  value = toset([for rule in local.rules : rule.alert])
}

locals {
  comparisons = {
    for name, expr in local.expr :
    name => one(distinct(regexall(local.threshold_patterns[split("/", name)[0]], expr)))
  }
}

output "thresholds" {
  value = { for name, c in local.comparisons : name => c[1] }
}

output "operators" {
  value = { for name, c in local.comparisons : name => c[0] }
}

output "windows" {
  # a rule without for fires on the first evaluation
  value = { for key, rule in local.keyed : key => try(rule["for"], "0s") }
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

locals {
  alertmanager = yamldecode(file("${path.module}/../../../../../platform/monitoring/alertmanager/values.yaml"))

  holiday_intervals = one([
    for t in local.alertmanager.alertmanager.config.time_intervals : t.time_intervals if t.name == "holidays"
  ])
}

output "holidays" {
  value = [for d in local.holiday_intervals : format("%s-%02d-%02d", d.years[0], tonumber(d.months[0]), tonumber(d.days_of_month[0]))]
}

variable "holiday_starts" {
  type    = any
  default = []
}

variable "gpu_downtime" {
  type    = any
  default = null
}
