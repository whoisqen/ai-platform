mock_provider "nebius" {}

variables {
  project_id = "project-e00test"
  region     = "eu-north1"
  name       = "test"
}

run "unseal_key_is_aes_256_in_the_project" {
  command = plan

  assert {
    condition = (
      nebius_kms_v1_symmetric_key.unseal.algorithm == "AES_256" &&
      nebius_kms_v1_symmetric_key.unseal.parent_id == "project-e00test" &&
      nebius_kms_v1_symmetric_key.unseal.region == "eu-north1" &&
      nebius_kms_v1_symmetric_key.unseal.name == "test-openbao-unseal"
    )
    error_message = "Unseal key: AES_256 in the environment's project and region."
  }
}

run "rejects_region_outside_eu" {
  command = plan

  variables {
    region = "us-central1"
  }

  expect_failures = [var.region]
}
