variable "api_url" {
  description = "Datadog API of the EU site."
  type        = string
  default     = "https://api.datadoghq.eu/"

  validation {
    condition     = var.api_url == "https://api.datadoghq.eu/"
    error_message = "api_url: only the EU site."
  }
}

variable "notification_targets" {
  description = "Datadog notification handles."
  type        = list(string)
}

variable "jira_targets" {
  description = "Datadog handles of the Jira integration."
  type        = list(string)
}
