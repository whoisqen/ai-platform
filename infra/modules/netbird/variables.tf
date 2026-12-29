variable "domain" {
  description = "Public name of the VPN server; its DNS record points to the public address."
  type        = string

  validation {
    condition     = can(regex("^[a-z0-9-]+(\\.[a-z0-9-]+)+$", var.domain))
    error_message = "domain: a host name without scheme or port."
  }
}

variable "acme_email" {
  description = "Contact of the certificate authority."
  type        = string
}

variable "admin_email" {
  description = "Local administrator of NetBird, created on the first start."
  type        = string
}

variable "admin_password_hash" {
  description = "bcrypt hash of the administrator password."
  type        = string
  sensitive   = true

  validation {
    condition     = can(regex("^\\$2[aby]\\$[0-9]{2}\\$[./A-Za-z0-9]{53}$", var.admin_password_hash))
    error_message = "admin_password_hash: a bcrypt hash, not a password."
  }
}

variable "secrets" {
  description = "Keys generated outside Git and kept with the root keys: without store_encryption_key a copy is useless."
  type = object({
    store_encryption_key = string
    relay_secret         = string
    session_cookie_key   = string
  })
  sensitive = true

  validation {
    condition = (
      can(regex("^[A-Za-z0-9+/]{43}=$", var.secrets.store_encryption_key)) &&
      length(var.secrets.relay_secret) >= 32 &&
      can(regex("^[0-9a-f]{32}$", var.secrets.session_cookie_key))
    )
    error_message = "secrets: openssl rand -base64 32, at least 32 characters, openssl rand -hex 16."
  }
}

variable "backup" {
  description = "Backup bucket and a key that may only upload to it."
  type = object({
    region            = string
    bucket            = string
    access_key_id     = string
    secret_access_key = string
  })
  sensitive = true

  validation {
    condition     = contains(["eu-north1", "eu-west1", "eu-west2", "eu-south1"], var.backup.region)
    error_message = "backup: only Nebius regions in the EU (eu-north1, eu-west1, eu-west2, eu-south1)."
  }
}

variable "restore" {
  description = "Key that reads the copies; set only to build a server in place of a lost one."
  type = object({
    access_key_id     = string
    secret_access_key = string
  })
  default   = null
  sensitive = true
}

variable "router_setup_key" {
  description = "Setup key of the routing peer, output of the rules; null before the rules are applied."
  type        = string
  default     = null
  sensitive   = true
}
