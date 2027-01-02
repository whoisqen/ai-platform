# Network policies of the cluster

`default-deny.yaml` denies all traffic of every pod outside `kube-system` (003, T017). The allowed directions of a service are in `platform/<group>/<name>/network-policy.yaml` or in the templates of its chart; Cilium adds them up.

Sync this directory by hand, after the services and their policies are in place: the Application that applies it has no automated sync. Deleting the policy restores open traffic.

The CSI driver of `platform/data/storage/prod` needs its `network-policy.yaml` applied first.

Checks: `make test-network`, and `python3 -B policies/network/tests/prod_flows_test.py` for the allow rules of the prod renders (downloads charts).
