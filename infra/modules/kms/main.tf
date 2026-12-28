# OpenBao 2.7 не має seal для Nebius KMS: без власного KMS-плагіна цей ключ його не розпечатує.
resource "nebius_kms_v1_symmetric_key" "unseal" {
  parent_id   = var.project_id
  region      = var.region
  name        = "${var.name}-openbao-unseal"
  description = "Wraps the OpenBao root key."
  algorithm   = "AES_256"

  # Без ключа копія OpenBao не читається.
  lifecycle {
    prevent_destroy = true
  }
}
