mock_provider "nebius" {}

variables {
  project_id  = "project-e00test"
  region      = "eu-north1"
  name        = "test"
  network_id  = "network-test"
  domain_name = "platform.internal."
  records = {
    api = { type = "A", data = "10.10.1.11" }
  }
}

run "private_zone_with_records" {
  command = apply

  assert {
    condition = (
      nebius_dns_v1_zone.this.vpc.primary_network_id == "network-test" &&
      nebius_dns_v1_zone.this.domain_name == "platform.internal."
    )
    error_message = "Зона приватна й прив'язана до мережі."
  }

  assert {
    condition = (
      nebius_dns_v1_record.this["api"].parent_id == nebius_dns_v1_zone.this.id &&
      nebius_dns_v1_record.this["api"].relative_name == "api" &&
      nebius_dns_v1_record.this["api"].data == "10.10.1.11"
    )
    error_message = "Запис має належати зоні."
  }
}

run "rejects_name_without_dot" {
  command = plan

  variables {
    domain_name = "platform.internal"
  }

  expect_failures = [var.domain_name]
}

run "rejects_single_label" {
  command = plan

  variables {
    domain_name = "internal."
  }

  expect_failures = [var.domain_name]
}

run "rejects_region_outside_eu" {
  command = plan

  variables {
    region = "us-central1"
  }

  expect_failures = [var.region]
}
