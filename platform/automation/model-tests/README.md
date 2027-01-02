# Model tests

Quality and speed tests of a new model or prompt version (008): the `model-tests` WorkflowTemplate (`workflow.yaml`) and the pre-merge check of pull requests (`premerge.yaml`). Namespace: `model-tests`.

## Judge

Both workflows run their comparison through `scripts/models/judge_server.py`, which creates the Deployment and Service `model-judge` of `judge.yaml`, waits up to one hour, and removes them after the run. The judge is `google/gemma-4-31B-it` at revision `842da3794eaa0b77d5f08bae87a17459d91ff475` on one GPU. It accepts only the test jobs and opens no connection of its own.

The mutex `model-judge` lets one run use it at a time. A release holds its own `model-release` mutex while its test run waits for this one; nothing that holds `model-judge` waits for a release.

## Weights

The operator creates them once, outside Git:

1. Create the PersistentVolumeClaim `judge-weights` in `model-tests` with `ReadWriteMany` access.
2. Write the checksum list of the files of the pinned revision (`SHA256SUMS`, format in [serving/weights](../../../serving/weights/README.md)) and a values file:

   ```yaml
   name: model-judge
   engine: vllm
   revision: "842da3794eaa0b77d5f08bae87a17459d91ff475"
   sha256: "<sha256 of SHA256SUMS>"
   sourceRepo: google/gemma-4-31B-it
   claimName: judge-weights
   ```

3. Download with the weights job:

   ```sh
   helm template model-judge serving/weights -f <values file> --set-file sums=SHA256SUMS | kubectl apply -n model-tests -f -
   ```

The job writes `.verified` when every file matches; the judge does not start without it.

## Settings

The Secret `model-tests-assistant`, created outside Git, holds `GATEWAY_URL`, `SEARCH_URL` and the role tokens `TOKEN_<ROLE>`. `JUDGE_URL` is set by `judge_server.py`.

## Depends on

- Argo Workflows (stage 006), the model gateway and document search.
- The PriorityClass `model-premerge` of `premerge.yaml`.

## Verification

`make test-release-network` checks the network directions, the judge manifest and how the workflows start it, without a cluster.
