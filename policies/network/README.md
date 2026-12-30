# Network policies of the cluster

`default-deny.yaml` denies all traffic of every pod outside `kube-system` (003, T017). The allowed directions of a service are in `platform/<group>/<name>/network-policy.yaml` or in the templates of its chart; Cilium adds them up.

No Application and no script applies this file yet. Apply it only after the exceptions for system pods (003, T028) and a run of the services on a live cluster: enforcement, kubelet probes and DNS under this policy are not verified.

Checks: `make test-network`.
