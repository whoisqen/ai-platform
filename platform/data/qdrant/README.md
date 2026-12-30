# Qdrant

Vector index of company documents (007, T014). The indexer (`apps/indexer`) writes it, `search_docs` (`apps/mcp-servers`) reads it.

Chart `qdrant/qdrant` 1.21.0, image `v1.21.0-unprivileged` pinned by digest, one replica with a persistent volume. Namespace: `qdrant`.

## Depends on

- `Secret` `qdrant-api-keys` with `api-key` (indexer) and `read-only-api-key` (search), created outside Git.
- A default StorageClass.

The chart's `apiKey` and `readOnlyApiKey` values are not used: they read the Secret with `lookup`, which returns nothing when Argo CD renders.

## Network

Ingress on port 6333 from the `indexer` and `mcp-search` pods only, no egress. The namespaces and labels of the clients are assumptions until their charts exist. Prometheus does not scrape it.

## State

No profile enables it: the Secret and the clients do not exist in a cluster. A live installation is not verified. There are no backups: the index can be rebuilt from the sources.

## Check

Without a cluster (needs the chart repository): `make test-qdrant`.
