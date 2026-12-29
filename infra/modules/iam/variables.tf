variable "project_id" {
  description = "Nebius project ID."
  type        = string
}

variable "name" {
  description = "Prefix of account and group names."
  type        = string
}

variable "service_accounts" {
  description = "Service accounts and the only grants each of them gets."
  type = map(object({
    description = string
    grants = list(object({
      resource_id = string
      role        = string
    }))
  }))

  validation {
    condition = alltrue([
      for account in values(var.service_accounts) :
      alltrue([for grant in account.grants : grant.role != "admin" && grant.role != "" && grant.resource_id != ""])
    ])
    error_message = "The admin role is forbidden, and every grant has a resource and a role."
  }
}
