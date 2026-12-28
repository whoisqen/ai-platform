variable "project_id" {
  description = "Nebius project ID."
  type        = string
}

variable "region" {
  description = "EU region of the key."
  type        = string

  validation {
    condition     = contains(["eu-north1", "eu-west1", "eu-west2", "eu-south1"], var.region)
    error_message = "region: only Nebius regions in the EU (eu-north1, eu-west1, eu-west2, eu-south1)."
  }
}

variable "name" {
  description = "Prefix of the key name, for example the environment name."
  type        = string
}
