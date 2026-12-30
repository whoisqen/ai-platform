mock_provider "nebius" {}

variables {
  project_id = "project-e00test"
  name       = "test"
  service_accounts = {
    backup = {
      description = "writes backups"
      grants      = [{ resource_id = "bucket-backup", role = "storage.uploader" }]
    }
  }
}

run "grant_goes_through_a_group" {
  command = apply

  assert {
    condition = (
      nebius_iam_v1_group_membership.this["backup"].parent_id == nebius_iam_v1_group.this["backup"].id &&
      nebius_iam_v1_group_membership.this["backup"].member_id == nebius_iam_v1_service_account.this["backup"].id
    )
    error_message = "The account belongs only to its own group."
  }

  assert {
    condition = (
      length(nebius_iam_v1_access_permit.this) == 1 &&
      one(values(nebius_iam_v1_access_permit.this)).parent_id == nebius_iam_v1_group.this["backup"].id &&
      one(values(nebius_iam_v1_access_permit.this)).resource_id == "bucket-backup" &&
      one(values(nebius_iam_v1_access_permit.this)).role == "storage.uploader"
    )
    error_message = "The group gets only the given role on the given resource."
  }
}

run "exposes_group_ids" {
  command = apply

  assert {
    condition     = output.group_ids["backup"] == nebius_iam_v1_group.this["backup"].id
    error_message = "Callers can name the group of an account in a bucket policy."
  }
}

run "no_grants_means_no_permits" {
  command = apply

  variables {
    service_accounts = {
      idle = { description = "no access yet", grants = [] }
    }
  }

  assert {
    condition     = length(nebius_iam_v1_access_permit.this) == 0
    error_message = "Without grants there is no access."
  }
}

run "rejects_admin_role" {
  command = plan

  variables {
    service_accounts = {
      root = {
        description = "too broad"
        grants      = [{ resource_id = "project-e00test", role = "admin" }]
      }
    }
  }

  expect_failures = [var.service_accounts]
}
