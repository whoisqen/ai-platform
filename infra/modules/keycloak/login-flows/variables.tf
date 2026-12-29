variable "realm_id" {
  description = "Realm that gets the flows."
  type        = string
}

variable "require_second_factor" {
  description = "Bind the browser flow that requires a one-time code."
  type        = bool
}
