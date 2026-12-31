output "monitors" {
  description = "Monitor definitions by signal key."
  value = {
    for key, m in datadog_monitor.this : key => {
      id                  = m.id
      name                = m.name
      signal              = local.routed_monitors[key].signal
      query               = m.query
      message             = m.message
      critical            = m.monitor_thresholds[0].critical
      require_full_window = m.require_full_window
    }
  }
}

output "gpu_downtime" {
  description = "Working hours mute of the GPU monitor."
  value = {
    timezone          = datadog_downtime_schedule.gpu_day.recurring_schedule.timezone
    rrule             = one(datadog_downtime_schedule.gpu_day.recurring_schedule.recurrence).rrule
    start             = one(datadog_downtime_schedule.gpu_day.recurring_schedule.recurrence).start
    duration          = one(datadog_downtime_schedule.gpu_day.recurring_schedule.recurrence).duration
    notify_end_states = datadog_downtime_schedule.gpu_day.notify_end_states
  }
}

output "holiday_starts" {
  description = "Start of each holiday mute of the on-call monitors."
  value       = [for d in datadog_downtime_schedule.on_call_holidays : one(d.recurring_schedule.recurrence).start]
}
