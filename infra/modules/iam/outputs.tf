output "service_account_ids" {
  value = { for key, account in nebius_iam_v1_service_account.this : key => account.id }
}

output "group_ids" {
  value = { for key, group in nebius_iam_v1_group.this : key => group.id }
}
