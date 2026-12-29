# Not used by OpenBao: 2.7 has no Nebius KMS seal, prod uses a static seal (platform/security/openbao).
resource "nebius_kms_v1_symmetric_key" "unseal" {
  parent_id   = var.project_id
  region      = var.region
  name        = "${var.name}-openbao-unseal"
  description = "Reserved for OpenBao unseal; not used until a Nebius KMS seal exists."
  algorithm   = "AES_256"

  # Without the key an OpenBao backup cannot be read.
  lifecycle {
    prevent_destroy = true
  }
}
