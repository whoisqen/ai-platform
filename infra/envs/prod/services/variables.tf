variable "state_bucket" {
  description = "Bucket that holds the cluster state."
  type        = string
}

variable "state_key" {
  description = "Object key of the cluster state."
  type        = string
}

variable "state_region" {
  type = string
}

variable "state_endpoint" {
  type = string

  validation {
    condition     = startswith(var.state_endpoint, "https://")
    error_message = "state_endpoint: https only."
  }
}
