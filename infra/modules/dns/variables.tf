variable "project_id" {
  description = "Nebius project ID."
  type        = string
}

variable "region" {
  description = "Region of the zone."
  type        = string
}

variable "name" {
  description = "Zone resource name."
  type        = string
}

variable "network_id" {
  description = "Zones are private: names resolve only inside this network."
  type        = string
}

variable "domain_name" {
  description = "FQDN with a trailing dot; it shadows the same public domain inside the network."
  type        = string

  validation {
    condition     = can(regex("^([a-z0-9]([a-z0-9-]*[a-z0-9])?\\.){2,}$", var.domain_name))
    error_message = "domain_name: щонайменше дві мітки й крапка в кінці, наприклад platform.internal."
  }
}

variable "records" {
  description = "Records of the zone by relative name."
  type = map(object({
    type = string
    data = string
    ttl  = optional(number, 300)
  }))
  default = {}
}
