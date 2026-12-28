output "cluster" {
  value = {
    for key in ["region", "gpu_platform", "gpu_preset", "subnet_id", "weights_filesystem_id"] :
    key => data.terraform_remote_state.cluster.outputs[key]
  }
}
