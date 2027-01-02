# Monitors of the platform alerts (004 T015).
module "datadog" {
  source = "../../../modules/datadog"

  notification_targets = var.notification_targets
  jira_targets         = var.jira_targets
}
