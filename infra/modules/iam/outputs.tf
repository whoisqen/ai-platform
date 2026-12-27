output "service_account_ids" {
  value = { for key, account in nebius_iam_v1_service_account.this : key => account.id }
}
