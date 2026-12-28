mock_provider "datadog" {
  mock_resource "datadog_monitor" {
    defaults = {
      id = "1"
    }
  }
}

variables {
  notification_targets = ["@test-oncall"]
}

# apply лише в імітацію провайдера, щоб виходи були відомі
run "monitors" {
  command = apply
}

# OpenTofu не бачить run.* в assert, тому звірка йде в модулі tests/rules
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
    error_message = "Назви моніторів і алертів Prometheus мають збігатися в обидва боки."
  }

  assert {
    condition = alltrue([
      for m in var.monitors : m.critical == output.thresholds[m.name]
    ])
    error_message = "Поріг монітора відрізняється від порогу правила Prometheus."
  }

  assert {
    condition = alltrue([
      for m in var.monitors :
      endswith(m.query, " ${m.name == "backup.job_last_success" ? ">" : "<="} ${output.thresholds[m.name]}")
    ])
    error_message = "Порівняння в запиті не відповідає порогу правила."
  }

  # "== 0 for N" це max(last_N) <= 0, а "> X for N" це min(last_N) > X
  assert {
    condition = alltrue([
      for m in var.monitors :
      startswith(m.query, "${m.name == "backup.job_last_success" ? "min" : "max"}(last_${output.windows[m.name]}):") && m.require_full_window
    ])
    error_message = "Вікно монітора має дорівнювати for правила."
  }

  assert {
    condition = alltrue([
      for m in var.monitors :
      strcontains(m.message, output.runbooks[m.name]) && strcontains(m.message, "@test-oncall")
    ])
    error_message = "Кожен монітор має посилання на інструкцію правила й отримувача."
  }
}

run "safe_monitors" {
  command = plan

  assert {
    condition     = alltrue([for m in datadog_monitor.this : m.type == "query alert"])
    error_message = "Лише монітори метрик: тексти запитів не мають потрапляти в Datadog."
  }

  assert {
    condition = toset([
      for m in datadog_monitor.this : m.name if m.on_missing_data == "show_and_notify_no_data"
    ]) == toset(["backup.job_last_success"])
    error_message = "Про відсутність даних сповіщає лише монітор копій."
  }

  # як у Prometheus: зниклий ряд закриває алерт
  assert {
    condition = alltrue([
      for m in datadog_monitor.this : m.on_missing_data == "resolve" if m.name != "backup.job_last_success"
    ])
    error_message = "Зникла група сервісу чи GPU має закривати алерт."
  }

  assert {
    condition = alltrue([
      for name in flatten([for m in datadog_monitor.this : regexall("\\{\\{\\s*([^}]*?)\\s*\\}\\}", m.message)]) :
      contains([
        "kube_namespace.name", "kube_deployment.name", "kube_stateful_set.name",
        "poddisruptionbudget.name", "kube_cronjob.name", "host.name", "gpu.name",
      ], name)
    ])
    error_message = "У повідомленні лише мітки групування."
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
    error_message = "GPU-алерт вимкнений лише в робочі дні від початку робочого часу."
  }

  # правило спрацьовує не раніше ніж через for після кінця дня
  assert {
    condition = var.gpu_downtime.duration == format("%dm",
      (output.day_hours.end - output.day_hours.start) * 60 + tonumber(trimsuffix(output.windows["gpu.idle_at_night"], "m"))
    )
    error_message = "Тривалість простою має відповідати годинам правила."
  }

  assert {
    condition     = toset(var.gpu_downtime.notify_end_states) == toset(["alert"])
    error_message = "Кінець простою сповіщає лише про простій, а не про вимкнений вузол."
  }
}

run "rejects_target_without_at" {
  command = plan

  variables {
    notification_targets = ["oncall"]
  }

  expect_failures = [var.notification_targets]
}
