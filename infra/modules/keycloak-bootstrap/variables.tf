variable "realm_name" {
  description = "Realm of the platform; the CI account manages this realm only."
  type        = string
}

variable "ci_client_id" {
  description = "Client ID of the service account that CI uses from now on."
  type        = string
  default     = "opentofu"
}
