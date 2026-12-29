terraform {
  required_version = ">= 1.13.0"

  # The server needs no provider; declared so that the tests in tests/ can mock the one of rules/.
  required_providers {
    netbird = {
      source  = "netbirdio/netbird"
      version = "0.0.11"
    }
  }
}
