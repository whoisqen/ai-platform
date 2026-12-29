# OpenBao 2.7 has no seal for Nebius KMS: without a custom KMS plugin this key does not unseal it.
resource "nebius_kms_v1_symmetric_key" "unseal" {
  parent_id   = var.project_id
  region      = var.region
  name        = "${var.name}-openbao-unseal"
  description = "Wraps the OpenBao root key."
  algorithm   = "AES_256"

  # Without the key an OpenBao backup cannot be read.
  lifecycle {
    prevent_destroy = true
  }
}
