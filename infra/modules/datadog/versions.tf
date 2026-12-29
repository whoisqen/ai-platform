terraform {
  required_version = ">= 1.13.0"

  required_providers {
    datadog = {
      source  = "datadog/datadog"
      version = "4.35.0"
    }
  }
}
