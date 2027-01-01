locals {
  runbooks = "https://github.com/whoisqen/ai-platform/blob/main/docs/runbooks"

  # one Prometheus service.up alert maps to several monitors: one per signal
  monitors = {
    service_up_deployment = {
      name     = "service.up"
      signal   = "deployment"
      critical = "0"
      # with desired = 0 the ratio has no value, so a service stopped by schedule is not counted
      query   = "max(last_10m):max:kubernetes_state.deployment.replicas_available{*} by {kube_namespace,kube_deployment} / max:kubernetes_state.deployment.replicas_desired{*} by {kube_namespace,kube_deployment} <= 0"
      summary = "Deployment {{kube_deployment.name}} ({{kube_namespace.name}}) has been unavailable for more than 10 minutes"
      runbook = "service-unavailable.md"
    }
    service_up_statefulset = {
      name     = "service.up"
      signal   = "statefulset"
      critical = "0"
      # KSM Core does not report available for StatefulSet, so ready is used here
      query   = "max(last_10m):max:kubernetes_state.statefulset.replicas_ready{*} by {kube_namespace,kube_stateful_set} / max:kubernetes_state.statefulset.replicas_desired{*} by {kube_namespace,kube_stateful_set} <= 0"
      summary = "StatefulSet {{kube_stateful_set.name}} ({{kube_namespace.name}}) has been unavailable for more than 10 minutes"
      runbook = "service-unavailable.md"
    }
    service_up_database = {
      name     = "service.up"
      signal   = "database-primary"
      critical = "0"
      query    = "max(last_10m):max:kubernetes_state.pdb.pods_healthy{poddisruptionbudget:*-primary} by {kube_namespace,poddisruptionbudget} <= 0"
      summary  = "Primary instance {{poddisruptionbudget.name}} ({{kube_namespace.name}}) has been unavailable for more than 10 minutes"
      runbook  = "service-unavailable.md"
    }
    backup_job_last_success = {
      name     = "backup.job_last_success"
      signal   = "cronjob"
      critical = "43200"
      # same assumption as in backup.yaml: only six-hour CronJobs have backup in the name without daily and weekly
      query   = "min(last_5m):max:kubernetes_state.cronjob.duration_since_last_successful{kube_cronjob:*backup*,!kube_cronjob:*daily*,!kube_cronjob:*weekly*} by {kube_namespace,kube_cronjob} > 43200"
      summary = "No successful backup of {{kube_cronjob.name}} for more than 12 hours, or backup data has disappeared"
      runbook = "backup-stale.md"
    }
    gpu_idle_at_night = {
      name     = "gpu.idle_at_night"
      signal   = "gpu"
      critical = "0"
      # the pool="shared" label is unverified: without relabeling the monitor sees the shared pool too
      query   = "max(last_30m):max:dcgm.gpu_utilization{!pool:shared} by {host,gpu} <= 0"
      summary = "GPU {{gpu.name}} on {{host.name}} is running idle outside the schedule"
      runbook = "gpu-idle.md"
    }
    scale_model_not_ready = {
      name     = "scale.model_not_ready"
      signal   = "model"
      critical = "0"
      # same assumption as in models.yaml: Deployment names equal the catalog model names
      query   = "max(last_5m):max:kubernetes_state.deployment.replicas_ready{kube_deployment IN (deepseek,qwen-shared,qwen-closed,qwen-code)} by {kube_namespace,kube_deployment} <= 0"
      summary = "Model {{kube_deployment.name}} ({{kube_namespace.name}}) is not ready for the working day"
      runbook = "model-not-ready.md"
    }
    model_waiting = {
      name     = "model.waiting"
      signal   = "queue"
      critical = "0"
      # metric and tag names are unverified: the agent does not scrape vLLM yet; 1m is the shortest window, the rule uses 30s
      query   = "min(last_1m):sum:vllm.num_requests.waiting{*} by {kube_namespace,model_name} > 0"
      summary = "Requests are waiting for a free replica of {{model_name.name}} ({{kube_namespace.name}})"
      runbook = "model-queue.md"
    }
    cache_hit_ratio_agent = {
      name     = "model.cache_hit_ratio"
      signal   = "agent"
      critical = "0.8"
      # metric and tag names are unverified: the agent does not scrape vLLM yet; the rule's traffic floor is not reproduced
      query   = "max(last_30m):sum:vllm.prefix_cache.hits{model_name:deepseek} by {kube_namespace,model_name}.as_rate() / sum:vllm.prefix_cache.queries{model_name:deepseek} by {kube_namespace,model_name}.as_rate() < 0.8"
      summary = "Prefix cache hits of the coding agent ({{model_name.name}}) are below 80%"
      runbook = "model-cache.md"
    }
    cache_hit_ratio_chat = {
      name     = "model.cache_hit_ratio"
      signal   = "chat"
      critical = "0.4"
      query    = "max(last_30m):sum:vllm.prefix_cache.hits{model_name IN (qwen-shared,qwen-closed)} by {kube_namespace,model_name}.as_rate() / sum:vllm.prefix_cache.queries{model_name IN (qwen-shared,qwen-closed)} by {kube_namespace,model_name}.as_rate() < 0.4"
      summary  = "Prefix cache hits of the chat ({{model_name.name}}) are below 40%"
      runbook  = "model-cache.md"
    }
    scale_second_replica_not_ready = {
      name     = "scale.second_replica_not_ready"
      signal   = "second-replica"
      critical = "2"
      # a missing Deployment is not seen; downtimes keep the 10:00-17:00 window
      query   = "max(last_5m):max:kubernetes_state.deployment.replicas_ready{kube_deployment:deepseek} by {kube_namespace,kube_deployment} < 2"
      summary = "DeepSeek ({{kube_namespace.name}}) has fewer than two ready replicas"
      runbook = "model-not-ready.md#second-deepseek-replica"
    }
    # indexer metric names are unverified: the indexer has no chart and nothing scrapes it yet
    index_lag = {
      name     = "index.lag"
      signal   = "index-lag"
      critical = "900"
      query    = "min(last_1m):max:indexer.lag_seconds{*} by {kube_namespace} > 900"
      summary  = "The search index ({{kube_namespace.name}}) is more than 15 minutes behind its sources"
      runbook  = "index-behind.md"
    }
    index_mismatch = {
      name     = "index.mismatch"
      signal   = "index-mismatch"
      critical = "0.005"
      query    = "min(last_1m):max:indexer.reconcile_mismatch_ratio{*} by {kube_namespace} > 0.005"
      summary  = "Nightly reconciliation ({{kube_namespace.name}}) found more than 0.5% of documents out of step"
      runbook  = "index-behind.md"
    }
    # pool_cost.* are Prometheus recording rules: the agent does not collect them, the metric names are unverified
    cost_budget_50 = {
      name     = "cost.budget_50"
      signal   = "cost"
      critical = "10000"
      query    = "min(last_1m):max:pool_cost.month_usd{*} >= 10000"
      summary  = "GPU spend this month reached 50% of the $20,000 budget"
      runbook  = "cost.md#monthly-budget"
    }
    cost_budget_80 = {
      name     = "cost.budget_80"
      signal   = "cost"
      critical = "16000"
      query    = "min(last_1m):max:pool_cost.month_usd{*} >= 16000"
      summary  = "GPU spend this month reached 80% of the $20,000 budget"
      runbook  = "cost.md#monthly-budget"
    }
    cost_budget_100 = {
      name     = "cost.budget_100"
      signal   = "cost"
      critical = "20000"
      query    = "min(last_1m):max:pool_cost.month_usd{*} >= 20000"
      summary  = "GPU spend this month reached the $20,000 budget"
      runbook  = "cost.md#monthly-budget"
    }
    cost_forecast = {
      name     = "cost.forecast"
      signal   = "cost"
      critical = "20000"
      query    = "min(last_5m):max:pool_cost.month_forecast_usd{*} > 20000"
      summary  = "The GPU forecast for this month is over $20,000"
      runbook  = "cost.md#forecast"
    }
    cost_deepseek_day = {
      name     = "cost.deepseek_day"
      signal   = "cost"
      critical = "900"
      # canary days are not excluded here
      query   = "min(last_1m):max:pool_cost.deepseek_day_usd{*} > 900"
      summary = "DeepSeek cost over $900 today"
      runbook = "cost.md#deepseek-daily-cost"
    }
    cost_pool_off_schedule = {
      name     = "cost.pool_off_schedule"
      signal   = "pool-schedule"
      critical = "0"
      # the night-shift KEDA exception is not reproduced; wildcards in IN are unverified
      query   = "min(last_30m):max:kubernetes_state.deployment.replicas_desired{kube_deployment IN (deepseek*,qwen-closed*,qwen-code*)} by {kube_namespace,kube_deployment} > 0"
      summary = "Pool Deployment {{kube_deployment.name}} ({{kube_namespace.name}}) has been running outside the schedule for 30 minutes"
      runbook = "cost.md#pool-running-outside-the-schedule"
    }
  }

  # windows outside 10:00-17:00 on working days
  second_replica_off_hours = {
    morning = { days = "MO,TU,WE,TH,FR", from = "2026-12-28", start = "00:00", duration = "600m" }
    evening = { days = "MO,TU,WE,TH,FR", from = "2026-12-28", start = "17:00", duration = "420m" }
    weekend = { days = "SA,SU", from = "2027-01-02", start = "00:00", duration = "1d" }
  }

  # windows outside 07:50-19:00 on working days; holidays are not known here
  model_off_hours = {
    morning = { days = "MO,TU,WE,TH,FR", from = "2026-12-28", start = "00:00", duration = "470m" }
    evening = { days = "MO,TU,WE,TH,FR", from = "2026-12-28", start = "19:00", duration = "300m" }
    weekend = { days = "SA,SU", from = "2027-01-02", start = "00:00", duration = "1d" }
  }
}

# the routes of platform/monitoring/alertmanager: night pages always reach the on-call person
locals {
  night_signals = ["gpu", "pool-schedule"]
  # these rules fire in working hours only, so they never need a ticket
  day_signals = ["model", "second-replica"]

  routed_monitors = merge(
    {
      for key, m in local.monitors : key => merge(m, {
        route   = contains(local.night_signals, m.signal) ? "night-page" : "on-call"
        targets = var.notification_targets
      })
    },
    {
      for key, m in local.monitors : "${key}_ticket" => merge(m, { route = "jira", targets = var.jira_targets })
      if !contains(concat(local.night_signals, local.day_signals), m.signal)
    },
  )
}

resource "datadog_monitor" "this" {
  for_each = local.routed_monitors

  name    = each.value.name
  type    = "query alert"
  query   = each.value.query
  message = "${each.value.summary}\nRunbook: ${local.runbooks}/${each.value.runbook}\n${join(" ", each.value.targets)}"

  monitor_thresholds {
    critical = each.value.critical
  }

  require_full_window = true
  # a vanished backup metric raises a notification, like absent() in Prometheus
  on_missing_data = each.value.signal == "cronjob" ? "show_and_notify_no_data" : "resolve"

  tags = concat(
    ["managed_by:opentofu", "alert:${each.value.name}", "signal:${each.value.signal}"],
    each.value.route == "night-page" ? ["night_page:true"] : ["route:${each.value.route}"],
  )
}

# the GPU alert is muted during working hours; the rule's for covers the 30 minutes after they end
resource "datadog_downtime_schedule" "gpu_day" {
  scope = "*"

  monitor_identifier {
    monitor_id = tonumber(datadog_monitor.this["gpu_idle_at_night"].id)
  }

  recurring_schedule {
    timezone = "Europe/Kyiv"

    recurrence {
      rrule    = "FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR"
      start    = "2026-12-28T07:00:00"
      duration = "750m"
    }
  }

  display_timezone  = "Europe/Kyiv"
  notify_end_states = ["alert"]
  notify_end_types  = ["expired"]
}

resource "datadog_downtime_schedule" "model_off_hours" {
  for_each = local.model_off_hours

  scope = "*"

  monitor_identifier {
    monitor_id = tonumber(datadog_monitor.this["scale_model_not_ready"].id)
  }

  recurring_schedule {
    timezone = "Europe/Kyiv"

    recurrence {
      rrule    = "FREQ=WEEKLY;BYDAY=${each.value.days}"
      start    = "${each.value.from}T${each.value.start}:00"
      duration = each.value.duration
    }
  }

  display_timezone  = "Europe/Kyiv"
  notify_end_states = ["alert"]
  notify_end_types  = ["expired"]
}

resource "datadog_downtime_schedule" "second_replica_off_hours" {
  for_each = local.second_replica_off_hours

  scope = "*"

  monitor_identifier {
    monitor_id = tonumber(datadog_monitor.this["scale_second_replica_not_ready"].id)
  }

  recurring_schedule {
    timezone = "Europe/Kyiv"

    recurrence {
      rrule    = "FREQ=WEEKLY;BYDAY=${each.value.days}"
      start    = "${each.value.from}T${each.value.start}:00"
      duration = each.value.duration
    }
  }

  display_timezone  = "Europe/Kyiv"
  notify_end_states = ["alert"]
  notify_end_types  = ["expired"]
}

# ends 30 minutes after dayEnd, so the window holds off-schedule points only; holidays are not known
resource "datadog_downtime_schedule" "pool_day" {
  scope = "*"

  monitor_identifier {
    monitor_id = tonumber(datadog_monitor.this["cost_pool_off_schedule"].id)
  }

  recurring_schedule {
    timezone = "Europe/Kyiv"

    recurrence {
      rrule    = "FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR"
      start    = "2026-12-28T07:00:00"
      duration = "750m"
    }
  }

  display_timezone  = "Europe/Kyiv"
  notify_end_states = ["alert"]
  notify_end_types  = ["expired"]
}

# time downtimes of US2.2: on-call copies are muted outside working hours, Jira copies during them
locals {
  on_call_off_hours = {
    morning = { days = "MO,TU,WE,TH,FR", from = "2026-12-28", start = "00:00", duration = "420m" }
    evening = { days = "MO,TU,WE,TH,FR", from = "2026-12-28", start = "19:00", duration = "300m" }
    weekend = { days = "SA,SU", from = "2027-01-02", start = "00:00", duration = "1d" }
  }

  # the holidays of platform/monitoring/alertmanager; the tests compare the two lists
  holidays = toset([
    "2027-01-01", "2027-03-08", "2027-05-01", "2027-05-02", "2027-05-08", "2027-06-20",
    "2027-06-28", "2027-07-15", "2027-08-24", "2027-10-01", "2027-12-25",
  ])
}

resource "datadog_downtime_schedule" "on_call_off_hours" {
  for_each = local.on_call_off_hours

  scope = "*"

  monitor_identifier {
    monitor_tags = ["managed_by:opentofu", "route:on-call"]
  }

  recurring_schedule {
    timezone = "Europe/Kyiv"

    recurrence {
      rrule    = "FREQ=WEEKLY;BYDAY=${each.value.days}"
      start    = "${each.value.from}T${each.value.start}:00"
      duration = each.value.duration
    }
  }

  display_timezone  = "Europe/Kyiv"
  notify_end_states = ["alert"]
  notify_end_types  = ["expired"]
}

resource "datadog_downtime_schedule" "on_call_holidays" {
  for_each = local.holidays

  scope = "*"

  monitor_identifier {
    monitor_tags = ["managed_by:opentofu", "route:on-call"]
  }

  recurring_schedule {
    timezone = "Europe/Kyiv"

    recurrence {
      rrule    = "FREQ=DAILY;COUNT=1"
      start    = "${each.value}T00:00:00"
      duration = "1d"
    }
  }

  display_timezone  = "Europe/Kyiv"
  notify_end_states = ["alert"]
  notify_end_types  = ["expired"]
}

# on a weekday holiday a ticket therefore appears at 19:00, if the failure still lasts
resource "datadog_downtime_schedule" "jira_working_hours" {
  scope = "*"

  monitor_identifier {
    monitor_tags = ["managed_by:opentofu", "route:jira"]
  }

  recurring_schedule {
    timezone = "Europe/Kyiv"

    recurrence {
      rrule    = "FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR"
      start    = "2026-12-28T07:00:00"
      duration = "720m"
    }
  }

  display_timezone  = "Europe/Kyiv"
  notify_end_states = ["alert"]
  notify_end_types  = ["expired"]
}
