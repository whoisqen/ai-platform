variable "realm_name" {
  description = "Name of the realm; it is part of the token issuer."
  type        = string
}

variable "require_second_factor" {
  description = "Require a one-time code at every login, in the master realm too (FR-001); only local turns it off."
  type        = bool
  default     = true
}

variable "redirect_uris" {
  description = "Allowed redirect URIs of every service of access.json."
  type        = map(list(string))

  validation {
    condition = toset(keys(var.redirect_uris)) == toset(keys(jsondecode(file("${path.module}/access.json")).services)) && alltrue([
      for uris in values(var.redirect_uris) : length(uris) > 0
    ])
    error_message = "redirect_uris needs a non-empty list for every service of access.json and no other keys."
  }

  validation {
    condition     = alltrue([for uri in flatten(values(var.redirect_uris)) : !strcontains(uri, "*") && uri != "+"])
    error_message = "Redirect URIs must be exact: a wildcard sends codes to addresses nobody listed."
  }
}

# The contract names no session lengths; these cover a working day.
variable "session_idle_timeout" {
  description = "Time without activity after which the login session ends."
  type        = string
  default     = "1h"
}

variable "session_max_lifespan" {
  description = "Longest login session."
  type        = string
  default     = "10h"
}
