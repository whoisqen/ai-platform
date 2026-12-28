locals {
  runbooks = "https://github.com/whoisqen/ai-platform/blob/main/docs/runbooks"

  # один алерт Prometheus service.up це кілька моніторів: по одному на сигнал
  monitors = {
    service_up_deployment = {
      name     = "service.up"
      signal   = "deployment"
      critical = "0"
      # за desired = 0 частка не має значення, тому зупинений розкладом сервіс не рахується
      query   = "max(last_10m):max:kubernetes_state.deployment.replicas_available{*} by {kube_namespace,kube_deployment} / max:kubernetes_state.deployment.replicas_desired{*} by {kube_namespace,kube_deployment} <= 0"
      summary = "Deployment {{kube_deployment.name}} ({{kube_namespace.name}}) недоступний понад 10 хвилин"
      runbook = "service-unavailable.md"
    }
    service_up_statefulset = {
      name     = "service.up"
      signal   = "statefulset"
      critical = "0"
      # KSM Core не віддає available для StatefulSet, тому тут ready
      query   = "max(last_10m):max:kubernetes_state.statefulset.replicas_ready{*} by {kube_namespace,kube_stateful_set} / max:kubernetes_state.statefulset.replicas_desired{*} by {kube_namespace,kube_stateful_set} <= 0"
      summary = "StatefulSet {{kube_stateful_set.name}} ({{kube_namespace.name}}) недоступний понад 10 хвилин"
      runbook = "service-unavailable.md"
    }
    service_up_database = {
      name     = "service.up"
      signal   = "database-primary"
      critical = "0"
      query    = "max(last_10m):max:kubernetes_state.pdb.pods_healthy{poddisruptionbudget:*-primary} by {kube_namespace,poddisruptionbudget} <= 0"
      summary  = "Первинний екземпляр {{poddisruptionbudget.name}} ({{kube_namespace.name}}) недоступний понад 10 хвилин"
      runbook  = "service-unavailable.md"
    }
    backup_job_last_success = {
      name     = "backup.job_last_success"
      signal   = "cronjob"
      critical = "43200"
      # припущення як у backup.yaml: лише шестигодинні CronJob мають backup у назві без daily і weekly
      query   = "min(last_5m):max:kubernetes_state.cronjob.duration_since_last_successful{kube_cronjob:*backup*,!kube_cronjob:*daily*,!kube_cronjob:*weekly*} by {kube_namespace,kube_cronjob} > 43200"
      summary = "Немає успішної копії {{kube_cronjob.name}} понад 12 годин або дані про копії зникли"
      runbook = "backup-stale.md"
    }
    gpu_idle_at_night = {
      name     = "gpu.idle_at_night"
      signal   = "gpu"
      critical = "0"
      # мітку pool="shared" не підтв.: без relabel монітор бачить і загальний пул
      query   = "max(last_30m):max:dcgm.gpu_utilization{!pool:shared} by {host,gpu} <= 0"
      summary = "GPU {{gpu.name}} на {{host.name}} працює без навантаження поза розкладом"
      runbook = "gpu-idle.md"
    }
  }
}

resource "datadog_monitor" "this" {
  for_each = local.monitors

  name    = each.value.name
  type    = "query alert"
  query   = each.value.query
  message = "${each.value.summary}\nІнструкція: ${local.runbooks}/${each.value.runbook}\n${join(" ", var.notification_targets)}"

  monitor_thresholds {
    critical = each.value.critical
  }

  require_full_window = true
  # зникнення метрики копій дає сповіщення, як absent() у Prometheus
  on_missing_data = each.value.signal == "cronjob" ? "show_and_notify_no_data" : "default"

  tags = concat(
    ["managed_by:opentofu", "alert:${each.value.name}", "signal:${each.value.signal}"],
    each.value.signal == "gpu" ? ["night_page:true"] : [],
  )
}

# GPU-алерт мовчить у робочий час; 30 хвилин після його кінця відповідають for правила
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
  notify_end_states = ["alert", "no data", "warn"]
  notify_end_types  = ["expired"]
}
