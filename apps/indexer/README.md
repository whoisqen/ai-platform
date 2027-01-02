# indexer

Keeps the Qdrant search index in step with document sources (stage 007, T015 and T016) and builds the graph of links (T029).

**The first version indexes Markdown (`.md`, `.markdown`) and plain text (`.txt`) only** in directories and Git. Other files are ignored: no PDF, Word, spreadsheets or scans. Confluence, Jira, CRM and helpdesk records are turned into Markdown (see Remote sources).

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

## Remote sources

**Tested only against hand-written responses (`internal/connectors/testdata`), never against a real system.**

| Type | Settings | Reads | Left out |
| --- | --- | --- | --- |
| `confluence` | `url`, `space` (numeric space id) | Cloud REST v2 pages, v1 read restrictions | Restricted pages and pages below them, pages under a folder or other non-page parent, archived pages |
| `jira` | `url`, `project` | Cloud REST v3 `search/jql` and issue, with description and comments | Issues with a security level, comments with a visibility rule or internal to a service desk; comments beyond the first reply page |
| `crm`, `helpdesk` | `url` | The imitation contract below; no product is chosen yet | Records with `restricted: true` |

Each needs `groups` (no `path_groups`: paths are record ids) and `token_env`, the name of the variable with the token. With `user_env` basic authentication is used (Atlassian Cloud), otherwise a bearer token. `url` must be `https` (plain `http` only on localhost); redirects are not followed. Access inside a system is not mapped to groups: whatever is not left out is readable by every group of the source.

A listing that fails or does not say that it is complete changes nothing. Confluence asks for the restrictions of every page on every poll, because changing them does not change the page version; a large space needs a longer interval.

Imitation contract: `GET /api/records?cursor=` returns `{"records": [{"id", "updated_at", "title", "body", "fields", "restricted"}], "next_cursor": ""}` (empty cursor on the last page), `GET /api/records/{id}` returns one record or 404.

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
  {"name": "tickets", "type": "helpdesk", "url": "https://helpdesk.example", "token_env": "HELPDESK_TOKEN",
   "groups": ["support"]},
  {"name": "api", "type": "git", "url": "https://git.example/api.git", "branch": "main",
   "groups": ["developers"], "owner": "platform"}
]}
```

Removing a source from the list removes its documents from the index. An empty list is refused. Git sources need the `git` command.

## Temporary uploads

`internal/uploads` indexes an oversized chat document into a collection of its own, for its owner only (the subject of a verified token). The chunks have no access groups, carry `uploader` and `expires_at` (24 hours), and are searched by `search_docs` when `QDRANT_UPLOADS_COLLECTION` is set. Vectors of uploads are not cached. Only Markdown and plain text, up to 100 MB. **It is not connected yet:** no endpoint receives files from the chat, so nothing calls it or its purge.

## Summaries

With `QDRANT_SUMMARIES_COLLECTION` set (not the documents collection) and `SUMMARY_URL`, `SUMMARY_MODEL` (and `SUMMARY_API_KEY`) pointing at an OpenAI-compatible chat endpoint, the indexer writes at 03:00 UTC:

- a summary of each section (source and top directory),
- a digest of the last day's tickets,
- a draft of a daily report from the last day's changes. Drafts are only indexed, never sent.

A summary has only the groups common to all its sources; without one the model is not called. Every 2 minutes summaries whose source changed, was deleted or lost all common groups are removed, and lost groups are taken off the rest. Digests and drafts expire after 7 days. `search_docs` reads them when it has the same `QDRANT_SUMMARIES_COLLECTION`. Keep the variable set while the collection exists, even without a model: without it nothing prunes. The quality of summaries with a real model is not checked. Set the variable on one indexer only: with several index versions, each would remove the summaries of the others, whose source revisions it does not know.

## Nightly reconciliation

At 02:00 UTC the indexer reads every document again and compares chunk IDs and groups with the collection. Differences (lost or extra chunks, wrong groups, chunks of deleted documents or removed sources) are queued and repaired by the workers. Nothing is deleted for a source or document that cannot be read, but chunks readable by more groups than configured are queued anyway. A change younger than 15 minutes is not counted, except such chunks.

## Unanswered questions

`internal/gaps` turns a list of unanswered questions into one weekly digest per section owner (previous Monday to Monday, UTC): repeats are counted once, questions are cut to 300 characters, no asker is kept, and an owner gets only questions of groups that read their section. **It is not connected yet:** nothing records unanswered questions, there is no delivery channel and no schedule. Storing question text needs a decision on retention and masking first.

## Metrics

With `INDEXER_METRICS_ADDR` (for example `:9090`) the indexer serves `/metrics`: `indexer_lag_seconds`, the longer of the oldest queued change and the time since the least recently listed source was listed, and `indexer_reconcile_mismatch_ratio` after a complete nightly run. Alerts: `observability/alerts/index.yaml`.

## Index versions

Search reads a Qdrant alias (`QDRANT_COLLECTION=documents` in search). Each version is a separate indexer with its own `QDRANT_COLLECTION` (`documents_v1`, `documents_v2`), `DATABASE_URL` and `INDEXER_CACHE_DIR`, so every version applies deletions and revoked access by itself. The alias name must not be the name of a collection.

```sh
indexer versions switch documents_v2  # refused if it answers fewer control questions than the current one
indexer versions check                # also run daily by the indexer, below; fails if the current version got worse, changes nothing
indexer versions rollback             # within 7 days of the switch
```

With `SEMANTIC_CACHE_URLS` set, `switch` and `rollback` also [flush the semantic cache](#semantic-cache-flush). A move that fails after the alias may have changed flushes too. If they report that the flush failed after the alias moved, run `indexer cache-flush`; do not repeat the move.

**Keep the previous indexer running for 7 days.** A rollback to a collection that is no longer updated would bring back deleted and revoked text. `rollback` and `switch` refuse a collection that holds a document the current one lacks, or lets more groups read it. After checking the difference a person may add `--accept-wider-access`, for example when the current version lost documents. The check compares documents and groups, not text removed inside a document. Without an alias, `switch` compares with the last recorded version; only the very first switch is not compared.

| Variable | Meaning |
| --- | --- |
| `VERSIONS_QUESTIONS` | JSON list of `{"question", "groups", "source", "path"}`, required |
| `QDRANT_ALIAS` | Default `documents` |
| `VERSIONS_DATABASE_URL`, `DATABASE_URL` | Where the last switch is recorded, the first when set; the same database for all three commands |
| `QDRANT_URL`, `QDRANT_API_KEY`, `EMBEDDINGS_URL`, `EMBEDDINGS_API_KEY` | As for the indexer; the model name is read from the collection |

A question is answered when its document is among the first 5 results of the hybrid query, without the reranker. Search embeds with its own configured model, so a new model also needs search reconfigured; until then it finds the new version by words only.

**Morning check.** An indexer with `VERSIONS_QUESTIONS` set runs `check` every day at 05:00 UTC and logs `morning check failed` or `morning check passed`; it changes nothing. Set it on one indexer only. It uses `QDRANT_ALIAS` and the `QDRANT_*` and `EMBEDDINGS_*` settings of that indexer. The records of switches are read from `VERSIONS_DATABASE_URL`, by default `DATABASE_URL`; `switch` and `rollback` must use the same database. Before the first `switch` the check fails, as there is nothing to compare with. No alert reads the log line yet.

Not done: a chart for the indexer or for a second one.

## Semantic cache flush

`SEMANTIC_CACHE_URLS` is a comma-separated list of the base URLs of all [semantic cache routers](../../platform/network/semantic-router/README.md), one per department, for example `http://semantic-cache-router-support.semantic-cache.svc:8080`. Unset means no flush. Set it for the indexer and for the `versions` commands.

The indexer sends `POST /api/v1/storage/response-cache/flush` to each router:

- at its start, retrying failed routers in the background (from 5 seconds up to 5 minutes) without delaying indexing;
- after a successful `versions switch` or `rollback`;
- on `indexer cache-flush`, which needs only this variable.

Every router is tried even if one fails. Ordinary document updates do not flush.

## Graph of links (T029)

With `NEO4J_URL` set, the indexer also rebuilds the graph in Neo4j every 2 minutes, without a model. `indexer graph-once` builds it a single time and needs only `INDEXER_CONFIG` and the `NEO4J_*` variables. A source takes part when it has one of these fields; both need `groups` (no `path_groups`). Only `files` and `git` sources can set them.

| Field | Meaning |
| --- | --- |
| `"service": "billing-api"` | The source is the code of this service; `owner` (the team) is required |
| `"records": true` | The source holds `.json` exports from CRM, helpdesk or Jira |

- **Technical links.** A service `calls` another when its code or configuration holds an `http`, `https` or `grpc` URL with the other service's name as host (`http://billing-api`, `http://billing-api.payments.svc.cluster.local`). Public domains, `host:port` values without a scheme, addresses assembled at run time and test files are not seen.
- **Business links.** An export is `{"records": [{"kind", "id", "name", "owner", "service", "customer"}]}`, `kind` being `customer`, `ticket`, `issue` or `deal`. A record is `about` its service and `for` its customer. The remote connectors (T023) do not produce this format yet.
- **Access.** Nodes and links carry the groups of their source. A node declared by two sources keeps only the groups both have. Links to undeclared nodes are dropped.
- **Failures.** Each build replaces the whole graph in one transaction. A source or file that cannot be read is left out, so revoked access never stays behind; it returns with the next successful build. A cancelled build writes nothing. If Neo4j is unreachable the old graph stays, with its old groups, until a write succeeds.

| Variable | Meaning |
| --- | --- |
| `NEO4J_URL` | HTTP address, for example `http://neo4j.neo4j:7474` |
| `NEO4J_USER`, `NEO4J_PASSWORD` | Required with the URL |

## Chunk payload

`doc_id` (`<source>/<path>`), `source`, `path`, `heading`, `text`, `groups`, `owner`, `modified_at`, `stale`, `model`, `model_version`. Search (T018) filters by `groups`. Each point has two named vectors: `dense` (the embedding, cosine) and `text` (sparse keyword terms of the heading and text, IDF applied by Qdrant). A collection created without them must be deleted; a new tokenizer version (`lexical.Version`) indexes every document again, so an index built before this change fills the new collection.

## Network

`network-policy.yaml` (namespace `indexer`, label `app.kubernetes.io/name: indexer`) allows only DNS, Qdrant, Neo4j and port 8080 of the semantic cache routers, and no ingress. The local chart applies it and adds PostgreSQL and the embedding server; Git sources and the metrics scrape stay closed.

## Not done yet

- No chart.
- Chunks lost from Qdrant are noticed by the nightly reconciliation, not before; a change of text in the store with the same ID is not noticed.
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

## Local chart

`chart/` is installed only in `local`: one indexer, a CPU embedding server (the `local-model` image), and a CloudNativePG database in namespace `postgres`. The sources are the demo documents, `support` open to group `support` and `sales` to group `sales`. Backups of this database are not configured.

Images come from the local registry; their tags are a hash of the build inputs (`scripts/local/chat-images.sh tag indexer`). After a code change, update the tag in `chart/values.yaml`; `make test-local-profile` fails until then. `make test-local-search` runs the indexer and the search server against real Qdrant and PostgreSQL with a stand-in model and issuer.
