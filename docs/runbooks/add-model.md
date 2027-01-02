# Adding a model

A model is described by one record, `serving/catalog/<profile>/<name>.yaml` (`local` or `prod`). Fields and rules: [schema.json](../../serving/catalog/schema.json) and the [catalog contract](../../specs/005-model-serving/contracts/model-catalog.md).

## Not built yet

- A local embedding record exists (`local-embedding`), served today by the indexer chart, not by a model release. Prod embedding, reranker and speech records (005 T008) are still missing because their revisions and file checksums are not in the repository. `clusters/local-lite` runs `local-chat`, `clusters/ci` runs `local-simulator`.
- Argo CD applications for models and gateway routes (`apps/gateway/`, 005 T013): merging a record does not deploy the model or expose it to clients.
- The `model-weights` PVC and a run of the weights job in a cluster. No chart image has been started in a cluster.

## Steps

1. Pick the weights revision (the 40-character commit SHA), set `sourceRepo` and write `serving/weights/sums/<repository>.sha256` in the `sha256sum` output format. The record's `sha256` is the checksum of the `SHA256SUMS` file itself.
2. Check the model license. Its identifier must be in [licenses.yaml](../../serving/catalog/licenses.yaml) (currently `Apache-2.0` and `MIT`). Adding an identifier needs a human decision, in a separate pull request.
3. Create the record. `name` equals the file name. An example with made-up values: [example-chat.yaml](../../serving/catalog/tests/valid/example-chat.yaml).
4. In the `shared` pool the sum of `gpu.memoryGiB` of all models must not exceed 90 GiB. In the other pools the limit applies to each model.
5. A `fallback`, if set, must be a record in the same profile.
6. Check from the repository root:

   ```sh
   mise exec -- make test-models
   RECORD=serving/catalog/<profile>/<name>.yaml
   mise exec -- helm template <name> serving/chart -f "$RECORD"
   mise exec -- helm template <name> serving/weights -f "$RECORD" --set-file sums=serving/weights/sums/<repository>.sha256
   ```

   The model chart denies all inbound traffic by default: allowed sources are set in `network.ingressFrom`. The simulator needs no weights, so skip the third command for it.
7. Open a pull request. The [models](../../.github/workflows/models.yml) check verifies the license, the schema and the card memory.

A separate job downloads the weights: [serving/weights](../../serving/weights/README.md). The model pod starts only with the verified-weights marker.

## New model names and alerts

The [scale.model_not_ready](model-not-ready.md) alert knows only `deepseek`, `qwen-shared`, `qwen-closed` and `qwen-code`. A model that runs on a schedule under another name must be added to the [rule](../../observability/alerts/models.yaml) and the [Datadog](../../infra/modules/datadog/main.tf) monitor.

## Rollback

Revert the commit with the record using `git revert` and a pull request. The weights stay on the volume; a person removes them.
