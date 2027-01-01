mock_provider "datadog" {
  mock_resource "datadog_monitor" {
    defaults = {
      id = "1"
    }
  }
}

variables {
  notification_targets = ["@test-oncall"]
  jira_targets         = ["@jira-TEST"]
}

# apply only against the mock provider, so that the outputs are known
run "monitors" {
  command = apply
}

# OpenTofu does not see run.* in assert, so the comparison happens in the tests/rules module
run "same_names_and_thresholds" {
  command = plan

  module {
    source = "./tests/rules"
  }

  variables {
    monitors = run.monitors.monitors
  }

  assert {
    condition     = toset([for m in var.monitors : m.name]) == output.names
    error_message = "Monitor names and Prometheus alert names must match in both directions."
  }

  assert {
    condition = alltrue([
      for m in var.monitors : m.critical == output.thresholds[join("/", compact([m.name, contains(["agent", "chat"], m.signal) ? m.signal : ""]))]
    ])
    error_message = "A monitor threshold differs from the Prometheus rule threshold."
  }

  assert {
    condition = alltrue([
      for m in var.monitors :
      endswith(m.query, " ${output.operators[join("/", compact([m.name, contains(["agent", "chat"], m.signal) ? m.signal : ""]))] == "==" ? "<=" : output.operators[join("/", compact([m.name, contains(["agent", "chat"], m.signal) ? m.signal : ""]))]} ${output.thresholds[join("/", compact([m.name, contains(["agent", "chat"], m.signal) ? m.signal : ""]))]}")
    ])
    error_message = "The query comparison does not match the rule threshold."
  }

  # "== 0" and "< X" are max(last_N), "> X" and ">= X" are min(last_N); Datadog windows start at 1m
  assert {
    condition = alltrue([
      for m in var.monitors :
      startswith(m.query, "${contains([">", ">="], output.operators[join("/", compact([m.name, contains(["agent", "chat"], m.signal) ? m.signal : ""]))]) ? "min" : "max"}(last_${contains(["0s", "30s"], output.windows[join("/", compact([m.name, contains(["agent", "chat"], m.signal) ? m.signal : ""]))]) ? "1m" : output.windows[join("/", compact([m.name, contains(["agent", "chat"], m.signal) ? m.signal : ""]))]}):") && m.require_full_window
    ])
    error_message = "The monitor window must equal the rule's for."
  }

  assert {
    condition = alltrue([
      for m in var.monitors :
      strcontains(m.message, output.runbooks[join("/", compact([m.name, contains(["agent", "chat"], m.signal) ? m.signal : ""]))]) && (strcontains(m.message, "@test-oncall") != strcontains(m.message, "@jira-TEST"))
    ])
    error_message = "Every monitor has a link to the rule's runbook and a recipient."
  }
}

run "safe_monitors" {
  command = plan

  assert {
    condition     = alltrue([for m in datadog_monitor.this : m.type == "query alert"])
    error_message = "Metric monitors only: query texts must not reach Datadog."
  }

  assert {
    condition = toset([
      for m in datadog_monitor.this : m.name if m.on_missing_data == "show_and_notify_no_data"
    ]) == toset(["backup.job_last_success"])
    error_message = "Only the backup monitor notifies about missing data."
  }

  # as in Prometheus: a vanished series resolves the alert
  assert {
    condition = alltrue([
      for m in datadog_monitor.this : m.on_missing_data == "resolve" if m.name != "backup.job_last_success"
    ])
    error_message = "A vanished service or GPU group must resolve the alert."
  }

  assert {
    condition = alltrue([
      for name in flatten([for m in datadog_monitor.this : regexall("\\{\\{\\s*([^}]*?)\\s*\\}\\}", m.message)]) :
      contains([
        "kube_namespace.name", "kube_deployment.name", "kube_stateful_set.name",
        "poddisruptionbudget.name", "kube_cronjob.name", "host.name", "gpu.name", "model_name.name",
      ], name)
    ])
    error_message = "The message contains grouping labels only."
  }
}

run "night_pages" {
  command = plan

  assert {
    condition = toset([
      for m in datadog_monitor.this : m.name if contains(m.tags, "night_page:true")
    ]) == toset(["gpu.idle_at_night", "cost.pool_off_schedule"])
    error_message = "The same alerts carry night_page as in the Prometheus rules."
  }
}

run "second_replica_alert_only_from_10_to_17" {
  command = plan

  assert {
    condition = { for name, d in datadog_downtime_schedule.second_replica_off_hours :
      name => "${d.recurring_schedule.recurrence[0].rrule} ${d.recurring_schedule.recurrence[0].start} ${d.recurring_schedule.recurrence[0].duration}"
      } == {
      morning = "FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR 2026-12-28T00:00:00 600m"
      evening = "FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR 2026-12-28T17:00:00 420m"
      weekend = "FREQ=WEEKLY;BYDAY=SA,SU 2027-01-02T00:00:00 1d"
    }
    error_message = "The second replica monitor is muted outside 10:00-17:00 on working days."
  }
}

run "off_schedule_alert_muted_in_working_hours" {
  command = plan

  assert {
    condition = (
      "${datadog_downtime_schedule.pool_day.recurring_schedule.recurrence[0].rrule} ${datadog_downtime_schedule.pool_day.recurring_schedule.recurrence[0].start} ${datadog_downtime_schedule.pool_day.recurring_schedule.recurrence[0].duration}"
      == "FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR 2026-12-28T07:00:00 750m"
    )
    error_message = "The pool monitor is muted from 07:00 to 19:30 on working days: dayEnd plus the 30 minute window."
  }
}

run "gpu_pages_outside_working_hours" {
  command = plan

  module {
    source = "./tests/rules"
  }

  variables {
    gpu_downtime = run.monitors.gpu_downtime
  }

  assert {
    condition = (
      var.gpu_downtime.timezone == "Europe/Kyiv" &&
      var.gpu_downtime.rrule == "FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR" &&
      endswith(var.gpu_downtime.start, format("T%02d:00:00", output.day_hours.start))
    )
    error_message = "The GPU alert is muted only on working days from the start of working hours."
  }

  # the rule fires no sooner than for after the day ends
  assert {
    condition = var.gpu_downtime.duration == format("%dm",
      (output.day_hours.end - output.day_hours.start) * 60 + tonumber(trimsuffix(output.windows["gpu.idle_at_night"], "m"))
    )
    error_message = "The downtime duration must match the rule hours."
  }

  assert {
    condition     = toset(var.gpu_downtime.notify_end_states) == toset(["alert"])
    error_message = "The end of the downtime notifies only about idleness, not about a switched-off node."
  }
}

run "model_alert_only_on_working_days" {
  command = plan

  assert {
    condition = { for name, d in datadog_downtime_schedule.model_off_hours :
      name => "${d.recurring_schedule.recurrence[0].rrule} ${d.recurring_schedule.recurrence[0].start} ${d.recurring_schedule.recurrence[0].duration}"
      } == {
      morning = "FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR 2026-12-28T00:00:00 470m"
      evening = "FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR 2026-12-28T19:00:00 300m"
      weekend = "FREQ=WEEKLY;BYDAY=SA,SU 2027-01-02T00:00:00 1d"
    }
    error_message = "The model monitor is muted outside 07:50-19:00 on working days."
  }
}

# US2.2: the same split as the routes of platform/monitoring/alertmanager
run "night_failures_become_tickets" {
  command = plan

  assert {
    condition = toset([
      for m in datadog_monitor.this : m.name if contains(m.tags, "route:jira")
      ]) == setsubtract(toset([for m in datadog_monitor.this : m.name]), [
      "gpu.idle_at_night", "cost.pool_off_schedule", "scale.model_not_ready", "scale.second_replica_not_ready",
    ])
    error_message = "Every alert that can fire at night without money being spent has a Jira copy."
  }

  assert {
    condition = alltrue([
      for m in datadog_monitor.this :
      strcontains(m.message, "@jira-TEST") == contains(m.tags, "route:jira") &&
      strcontains(m.message, "@test-oncall") != contains(m.tags, "route:jira")
    ])
    error_message = "A Jira copy notifies Jira only, every other monitor the on-call person only."
  }

  assert {
    condition = alltrue([
      for m in datadog_monitor.this : contains(m.tags, "night_page:true") != (contains(m.tags, "route:on-call") || contains(m.tags, "route:jira"))
    ])
    error_message = "Night pages have no route tag, so no working hours downtime mutes them."
  }

  assert {
    condition = alltrue([
      for key, m in datadog_monitor.this : m.query == datadog_monitor.this[trimsuffix(key, "_ticket")].query
    ])
    error_message = "A Jira copy watches the same query as its on-call monitor."
  }

  assert {
    condition = { for name, d in datadog_downtime_schedule.on_call_off_hours :
      name => "${d.recurring_schedule.recurrence[0].rrule} ${d.recurring_schedule.recurrence[0].start} ${d.recurring_schedule.recurrence[0].duration}"
      } == {
      morning = "FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR 2026-12-28T00:00:00 420m"
      evening = "FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR 2026-12-28T19:00:00 300m"
      weekend = "FREQ=WEEKLY;BYDAY=SA,SU 2027-01-02T00:00:00 1d"
    }
    error_message = "On-call monitors are muted outside 07:00-19:00 on working days."
  }

  assert {
    condition = (
      "${datadog_downtime_schedule.jira_working_hours.recurring_schedule.recurrence[0].rrule} ${datadog_downtime_schedule.jira_working_hours.recurring_schedule.recurrence[0].start} ${datadog_downtime_schedule.jira_working_hours.recurring_schedule.recurrence[0].duration}"
      == "FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR 2026-12-28T07:00:00 720m"
    )
    error_message = "Jira copies are muted during working hours."
  }

  assert {
    condition = (
      alltrue([for d in datadog_downtime_schedule.on_call_off_hours : toset(d.monitor_identifier.monitor_tags) == toset(["managed_by:opentofu", "route:on-call"])]) &&
      alltrue([for d in datadog_downtime_schedule.on_call_holidays : toset(d.monitor_identifier.monitor_tags) == toset(["managed_by:opentofu", "route:on-call"])]) &&
      toset(datadog_downtime_schedule.jira_working_hours.monitor_identifier.monitor_tags) == toset(["managed_by:opentofu", "route:jira"])
    )
    error_message = "Each downtime selects the monitors of one route."
  }
}

run "holidays_match_alertmanager" {
  command = plan

  module {
    source = "./tests/rules"
  }

  variables {
    holiday_starts = run.monitors.holiday_starts
  }

  assert {
    condition     = toset(var.holiday_starts) == toset([for d in output.holidays : "${d}T00:00:00"])
    error_message = "The on-call holidays must be the holidays of Alertmanager."
  }
}

run "rejects_jira_target_without_at" {
  command = plan

  variables {
    jira_targets = ["jira-OPS"]
  }

  expect_failures = [var.jira_targets]
}

run "rejects_target_without_at" {
  command = plan

  variables {
    notification_targets = ["oncall"]
  }

  expect_failures = [var.notification_targets]
}
