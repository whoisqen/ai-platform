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
  }
}

resource "datadog_monitor" "this" {
  for_each = local.monitors

  name    = each.value.name
  type    = "query alert"
  query   = each.value.query
  message = "${each.value.summary}\nRunbook: ${local.runbooks}/${each.value.runbook}\n${join(" ", var.notification_targets)}"

  monitor_thresholds {
    critical = each.value.critical
  }

  require_full_window = true
  # a vanished backup metric raises a notification, like absent() in Prometheus
  on_missing_data = each.value.signal == "cronjob" ? "show_and_notify_no_data" : "resolve"

  tags = concat(
    ["managed_by:opentofu", "alert:${each.value.name}", "signal:${each.value.signal}"],
    each.value.signal == "gpu" ? ["night_page:true"] : [],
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
