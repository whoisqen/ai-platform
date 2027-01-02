# Neo4j

Graph of technical and business links (007, T028). The indexer (`apps/indexer`) writes it, `query_graph` (`apps/mcp-servers`) reads it.

Community image `5.26.35-community` pinned by digest, one replica with a persistent volume. Namespace: `neo4j`. The templates are plain manifests: the upstream chart repository was not reachable when this was written.

## Depends on

- `Secret` `neo4j-auth` with `auth` (`neo4j/<password>`). With `values-prod.yaml` it comes from OpenBao `neo4j/neo4j-auth` through the SecretStore `openbao` (`docs/secrets.md`). `NEO4J_AUTH` sets only the initial password: rotation needs `ALTER CURRENT USER` in Neo4j first, a restart does not change it.
- A default StorageClass.

## Access

Community Edition has no read-only users, so the graph server holds the same credential as the indexer. It sends only fixed statements in read access mode; the network policy limits who can connect. Group filtering is done by the graph server, not by Neo4j.

## Network

Ingress on port 7474 (HTTP) from the `indexer` and `mcp-graph` pods only, no egress. The namespaces and labels of the clients are assumptions until their charts exist. Traffic is not encrypted.

## State

No profile enables it: the Secret and the clients do not exist in a cluster. A live installation is not verified. There are no backups: the graph is rebuilt from the sources.

## Check

`make test-neo4j` (needs `kyverno` on the path) checks the manifests and applies the image, pod and secret policies. `make test-graph` (needs Docker) runs the image with the same restrictions.
