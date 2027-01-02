variable "repository" {
  description = "Name of the repository, without the owner."
  type        = string
}

variable "required_approvals" {
  type    = number
  default = 0
}
