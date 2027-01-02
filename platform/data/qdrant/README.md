# Qdrant

Vector index of company documents (007, T014). The indexer (`apps/indexer`) writes it, `search_docs` (`apps/mcp-servers`) reads it.

Chart `qdrant/qdrant` 1.21.0, image `v1.21.0-unprivileged` pinned by digest, one replica with a persistent volume. Namespace: `qdrant`.

## Depends on

- `Secret` `qdrant-api-keys` with `api-key` (indexer) and `read-only-api-key` (search). With `values-prod.yaml` it comes from OpenBao `qdrant/qdrant-api-keys` through the SecretStore `openbao` (`docs/secrets.md`); a person enters the values. Local creates it in `scripts/local/up.sh`. Reloader restarts the pod after a change.
- A default StorageClass.

The chart's `apiKey` and `readOnlyApiKey` values are not used: they read the Secret with `lookup`, which returns nothing when Argo CD renders.

## Network

Ingress on port 6333 from the `indexer` and `mcp-search` pods only, no egress. The namespaces and labels of the clients are assumptions until their charts exist. Prometheus does not scrape it.

## State

Only `local` enables it (`clusters/local/apps/qdrant.yaml`, wave 11), and `scripts/local/up.sh` creates `qdrant-api-keys` with random keys. Its clients are not deployed yet. A live installation is not verified, nor is its memory on the 3 GiB local nodes. There are no backups: the index can be rebuilt from the sources.

## Check

Without a cluster (needs the chart repository): `make test-qdrant`.
