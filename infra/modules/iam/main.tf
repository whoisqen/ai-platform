locals {
  grants = merge([
    for account, spec in var.service_accounts : {
      for index, grant in spec.grants : "${account}/${index}" => merge(grant, { account = account })
    }
  ]...)
}

# Ключі доступу тут не створюються: секрет потрапив би в стан.
resource "nebius_iam_v1_service_account" "this" {
  for_each = var.service_accounts

  parent_id   = var.project_id
  name        = "${var.name}-${each.key}"
  description = each.value.description
}

# Права отримує група, а не сам обліковий запис: так влаштований IAM Nebius.
resource "nebius_iam_v1_group" "this" {
  for_each = var.service_accounts

  parent_id = var.project_id
  name      = "${var.name}-${each.key}"
}

resource "nebius_iam_v1_group_membership" "this" {
  for_each = var.service_accounts

  parent_id = nebius_iam_v1_group.this[each.key].id
  member_id = nebius_iam_v1_service_account.this[each.key].id
}

resource "nebius_iam_v1_access_permit" "this" {
  for_each = local.grants

  parent_id   = nebius_iam_v1_group.this[each.value.account].id
  resource_id = each.value.resource_id
  role        = each.value.role
}
