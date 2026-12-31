variable "notification_targets" {
  description = "Datadog notification handles, for example @oncall."
  type        = list(string)

  validation {
    condition     = length(var.notification_targets) > 0 && alltrue([for t in var.notification_targets : can(regex("^@[A-Za-z0-9._@-]+$", t))])
    error_message = "notification_targets: at least one recipient, each starting with @."
  }
}

variable "jira_targets" {
  description = "Datadog handles of the Jira integration that open a ticket, for example @jira-OPS."
  type        = list(string)

  validation {
    condition     = length(var.jira_targets) > 0 && alltrue([for t in var.jira_targets : can(regex("^@[A-Za-z0-9._@-]+$", t))])
    error_message = "jira_targets: at least one recipient, each starting with @."
  }
}
