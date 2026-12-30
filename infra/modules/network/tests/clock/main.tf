# Expiry times relative to the run, known before the module under test is planned.
output "soon" {
  value = timeadd(plantimestamp(), "1h")
}

output "too_late" {
  value = timeadd(plantimestamp(), "9h")
}

# Declared so that the test's mock provider is the only one needed.
terraform {
  required_providers {
    nebius = {
      source  = "nebius/nebius"
      version = "0.6.103"
    }
  }
}
