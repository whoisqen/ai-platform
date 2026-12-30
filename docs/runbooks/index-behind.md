# Search index behind or out of step

Alerts from [index.yaml](../../observability/alerts/index.yaml):

- `index.lag`: a change has waited more than 15 minutes, or a source has not been listed for that long.
- `index.mismatch`: the last nightly reconciliation found more than 0.5% of documents with lost, extra or wrongly shared chunks.

## Limits

The indexer has no chart yet, so nothing scrapes these metrics and the commands below have not been run on a cluster. The mismatch ratio is kept in memory: after a restart it is missing until the next night.

## Diagnosis

Read the indexer log. It names the source and path, never the document text.

- `poll failed`: the source is unreachable. Its documents stay in the index, including revoked ones that only the source knows about.
- `indexing failed`: the model, Qdrant or PostgreSQL does not answer. Removals do not need the model.
- `reconciliation incomplete`: some documents could not be read; nothing of theirs was deleted, only rights wider than configured were queued for removal.
- `reconciled` with `mismatched` above zero: repairs are queued. Find why chunks were lost, for example a restored or emptied Qdrant volume.

## Action

Restore the dependency; queued events are retried and nothing needs to be queued by hand. If access was revoked and the indexer cannot remove it, stop search until it can.

## Closing

`index.lag` clears when the queue drains and every source lists again. `index.mismatch` clears after a later reconciliation finds 0.5% or less.
