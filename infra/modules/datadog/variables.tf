variable "notification_targets" {
  description = "Datadog notification handles, for example @oncall."
  type        = list(string)

  validation {
    condition     = length(var.notification_targets) > 0 && alltrue([for t in var.notification_targets : can(regex("^@[A-Za-z0-9._@-]+$", t))])
    error_message = "notification_targets: at least one recipient, each starting with @."
  }
}
