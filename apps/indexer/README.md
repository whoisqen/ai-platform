# indexer

Keeps the Qdrant search index in step with document sources (stage 007, T015 and T016) and builds the graph of links (T029).

**The first version indexes Markdown (`.md`, `.markdown`) and plain text (`.txt`) only.** Other files are ignored: no PDF, Word, spreadsheets or scans.

## How it works

1. Every 2 minutes each source is listed and compared with the indexed state in PostgreSQL. Differences become events, one per document. There is no webhook.
2. A change to an already indexed document is urgent. An urgent event never calls the model: it removes outdated chunks, applies groups and then waits as a normal event to be embedded. One worker takes any event, a second one only urgent events, so removals do not wait for embedding.
   A newer change cancels the embedding of an older revision. Before writing, the document is read again, so a document deleted meanwhile is not written.
3. A document is split by headings and paragraphs, one chunk per paragraph, 2000 characters at most. Paragraphs are never merged, so an edit does not move other boundaries.
4. A vector is cached by the hash of the chunk text, the model name and the model version. The cache holds only vectors.
5. A changed paragraph is missing from the index until its vector is computed.

A failed event is retried with a growing delay, up to 1 minute for urgent events and 10 minutes for the others, and is never dropped. A failed listing (missing directory, unreachable repository) deletes nothing. A directory that exists but is empty, such as an unmounted volume, counts as all documents deleted; the embedding cache makes indexing them again cheap. Each source is polled on its own, with a 10 minute limit.

An unreadable subdirectory is logged and its indexed documents are kept; the rest of the source is processed. Names that are not valid UTF-8 are logged and skipped. Run one replica, and stop the old process before the new one starts (`Recreate`, not a rolling update): the removal guarantees assume a single indexer, and an old configuration could apply revoked groups again.

After a crash the document in progress stays leased for up to 15 minutes.

## Access

Groups come from the source configuration only, never from document content. The configuration is read at startup, so a change of access needs a restart. A `path_groups` key is a relative directory ending with `/`. Lost groups are removed from chunks before the source is listed, so an unavailable source cannot keep them. A path without groups is not indexed. A source sets `groups` or `path_groups`, never both, so a mistyped prefix leaves documents out instead of giving them default groups; a prefix that matches nothing is logged. A path that matches a longer rule only when letter case is ignored is not indexed. Other misspellings cannot be detected, so check the warnings. Group names must match `specs/003-identity-security/contracts/groups.md`. Symbolic links and hidden files are ignored.

A document not modified for more than 12 months is marked `stale`. For files this is the modification time, for Git the date of the last commit that touched the path.

## Configuration

| Variable | Meaning |
| --- | --- |
| `INDEXER_CONFIG` | Path to the source list, required |
| `DATABASE_URL` | PostgreSQL, required |
| `QDRANT_URL`, `QDRANT_API_KEY` | Qdrant; the URL is required |
| `QDRANT_COLLECTION` | Default `documents` |
| `EMBEDDINGS_URL`, `EMBEDDINGS_API_KEY` | OpenAI-compatible endpoint without `/v1/embeddings`; the URL is required |
| `EMBEDDINGS_MODEL`, `EMBEDDINGS_MODEL_VERSION` | Required; a new value indexes everything again |
| `INDEXER_CACHE_DIR` | Git mirrors, default a directory under the system temporary directory |

```json
{"sources": [
  {"name": "docs", "type": "files", "root": "/data/docs",
   "path_groups": {"support/": ["support"], "sales/": ["sales"]}},
  {"name": "api", "type": "git", "url": "https://git.example/api.git", "branch": "main",
   "groups": ["developers"], "owner": "platform"}
]}
```

Removing a source from the list removes its documents from the index. An empty list is refused. Git sources need the `git` command.

## Graph of links (T029)

With `NEO4J_URL` set, the indexer also rebuilds the graph in Neo4j every 2 minutes, without a model. `indexer graph-once` builds it a single time and needs only `INDEXER_CONFIG` and the `NEO4J_*` variables. A source takes part when it has one of these fields; both need `groups` (no `path_groups`).

| Field | Meaning |
| --- | --- |
| `"service": "billing-api"` | The source is the code of this service; `owner` (the team) is required |
| `"records": true` | The source holds `.json` exports from CRM, helpdesk or Jira |

- **Technical links.** A service `calls` another when its code or configuration holds an `http`, `https` or `grpc` URL with the other service's name as host (`http://billing-api`, `http://billing-api.payments.svc.cluster.local`). Public domains, `host:port` values without a scheme, addresses assembled at run time and test files are not seen.
- **Business links.** An export is `{"records": [{"kind", "id", "name", "owner", "service", "customer"}]}`, `kind` being `customer`, `ticket`, `issue` or `deal`. A record is `about` its service and `for` its customer. Connectors that produce this format from the real systems do not exist yet (T023).
- **Access.** Nodes and links carry the groups of their source. A node declared by two sources keeps only the groups both have. Links to undeclared nodes are dropped.
- **Failures.** Each build replaces the whole graph in one transaction. A source or file that cannot be read is left out, so revoked access never stays behind; it returns with the next successful build. A cancelled build writes nothing. If Neo4j is unreachable the old graph stays, with its old groups, until a write succeeds.

| Variable | Meaning |
| --- | --- |
| `NEO4J_URL` | HTTP address, for example `http://neo4j.neo4j:7474` |
| `NEO4J_USER`, `NEO4J_PASSWORD` | Required with the URL |

## Chunk payload

`doc_id` (`<source>/<path>`), `source`, `path`, `heading`, `text`, `groups`, `owner`, `modified_at`, `stale`, `model`, `model_version`. Search (T018) filters by `groups`. Each point has two named vectors: `dense` (the embedding, cosine) and `text` (sparse keyword terms of the heading and text, IDF applied by Qdrant). A collection created without them must be deleted; a new tokenizer version (`lexical.Version`) indexes every document again, so an index built before this change fills the new collection.

## Not done yet

- No chart.
- Index versions and switching (T022), nightly reconciliation (T024): chunks lost from Qdrant are not noticed until the document changes.
- A new model with another vector size needs a new collection.
- Real priority of employee queries over indexing needs the gateway queue (005). The indexer only sends small sequential batches and backs off on `429` and `503`.
- Owners are not notified about rejected documents, and the 2000-page limit is not checked (only 500 MB).
- The embedding cache is never cleaned.

## Image

`apps/indexer/Dockerfile` is picked up by the image pipeline, which also runs the smoke test. The runtime base is `cgr.dev/chainguard/git`, because Git sources need the `git` command. The container needs a writable `/tmp` or `INDEXER_CACHE_DIR`.

```sh
docker build -t indexer:dev apps/indexer
apps/indexer/smoke_test.sh indexer:dev
```

## Tests

```sh
make test-indexer           # fakes for Qdrant and the model, no Docker
make test-indexer-postgres  # queue, cache and file names against PostgreSQL in a throwaway container
```
