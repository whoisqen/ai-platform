# indexer

Keeps the Qdrant search index in step with document sources (stage 007, T015 and T016).

**The first version indexes Markdown (`.md`, `.markdown`) and plain text (`.txt`) only.** Other files are ignored: no PDF, Word, spreadsheets or scans.

## How it works

1. Every 2 minutes each source is listed and compared with the indexed state in PostgreSQL. Differences become events, one per document. There is no webhook.
2. A worker takes events from the queue. A second worker takes only deletions and revoked access.
3. A document is split by headings and paragraphs, one chunk per paragraph, 2000 characters at most. Paragraphs are never merged, so an edit does not move other boundaries.
4. A vector is cached by the hash of the chunk text, the model name and the model version. The cache holds only vectors.
5. Old chunks are deleted and new access groups are applied before the model is called, so both work while the model is down. A changed paragraph is missing from the index until its vector is computed.

A failed event is retried with a growing delay, up to 10 minutes, and is never dropped. A failed listing (missing directory, unreachable repository) deletes nothing. A directory that exists but is empty, such as an unmounted volume, counts as all documents deleted; the embedding cache makes indexing them again cheap. Each source is polled on its own, with a 10 minute limit.

After a crash the document in progress stays leased for up to 15 minutes.

## Access

Groups come from the source configuration only, never from document content. The configuration is read at startup, so a change of access needs a restart. A `path_groups` key must end with `/`. A path without groups is not indexed. Group names must match `specs/003-identity-security/contracts/groups.md`. Symbolic links and hidden files are ignored.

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

## Chunk payload

`doc_id` (`<source>/<path>`), `source`, `path`, `heading`, `text`, `groups`, `owner`, `modified_at`, `stale`, `model`, `model_version`. Search (T018) must filter by `groups`.

## Not done yet

- No image or chart (T003 adds the image).
- Index versions and switching (T022), nightly reconciliation (T024): chunks lost from Qdrant are not noticed until the document changes.
- A new model with another vector size needs a new collection.
- Real priority of employee queries over indexing needs the gateway queue (005). The indexer only sends small sequential batches and backs off on `429` and `503`.
- Owners are not notified about rejected documents, and the 2000-page limit is not checked (only 500 MB).
- The embedding cache is never cleaned.

## Tests

```sh
make test-indexer           # fakes for Qdrant and the model, no Docker
make test-indexer-postgres  # queue and cache against PostgreSQL in a throwaway container
```
