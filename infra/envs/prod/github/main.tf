# Protection of the main branch (002 T018).
module "github" {
  source = "../../../modules/github"

  repository         = var.repository
  required_approvals = var.required_approvals
}
