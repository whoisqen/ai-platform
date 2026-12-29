variables {
  state_bucket   = "test-state"
  state_key      = "test/cluster.tfstate"
  state_region   = "eu-north1"
  state_endpoint = "https://storage.eu-north1.nebius.cloud"
}

override_data {
  target = data.terraform_remote_state.cluster
  values = {
    outputs = {
      region                = "eu-north1"
      gpu_platform          = "gpu-h200-sxm"
      gpu_preset            = "8gpu-128vcpu-1600gb"
      subnet_id             = "vpcsubnet-e00test"
      weights_filesystem_id = "computefilesystem-e00test"
    }
  }
}

run "reads_only_cluster_outputs" {
  command = apply

  assert {
    condition     = output.cluster.gpu_platform == "gpu-h200-sxm" && output.cluster.weights_filesystem_id == "computefilesystem-e00test"
    error_message = "services takes values from the cluster state outputs."
  }
}

run "rejects_plain_http_endpoint" {
  command = plan

  variables {
    state_endpoint = "http://storage.example.invalid"
  }

  expect_failures = [var.state_endpoint]
}
