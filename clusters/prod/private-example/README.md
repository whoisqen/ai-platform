# Example of the private values repository

Fake values only. The private repository holds the real ones under the same names: `clusters/prod/<name>.yaml` mirrors `<name>.yaml` of this directory.

Argo CD reads a file as the last value file of the application with that name. `argocd.yaml` is passed to `helm` with `-f`.

A file holds only the keys that differ; a list is replaced as a whole. `make test-private-values` checks that every placeholder of the prod renders has a key here.

Setup: [private values runbook](../../../docs/runbooks/private-values.md).
