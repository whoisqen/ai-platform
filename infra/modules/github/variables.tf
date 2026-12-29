variable "repository" {
  description = "Name of an existing repository, without the owner; the provider takes the owner and token from the environment."
  type        = string
}

# A new workflow that runs on every pull request adds its job name here.
variable "required_checks" {
  description = "Job names of GitHub Actions checks that must pass before a merge into main."
  type        = set(string)
  default     = ["checks", "infra", "manifests", "models", "secrets"]

  validation {
    condition     = length(var.required_checks) > 0
    error_message = "required_checks: at least one check is needed."
  }
}

# GitHub does not let authors approve their own pull requests, so a sole maintainer needs 0.
variable "required_approvals" {
  description = "Approving reviews needed before a merge; raise it once a second maintainer exists."
  type        = number
  default     = 0
}
