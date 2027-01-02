output "service_account_ids" {
  value = { for key, account in nebius_iam_v1_service_account.this : key => account.id }
}

output "group_ids" {
  value = { for key, group in nebius_iam_v1_group.this : key => group.id }
}

output "grants" {
  value = { for key, permit in nebius_iam_v1_access_permit.this : key => { resource_id = permit.resource_id, role = permit.role } }
}
