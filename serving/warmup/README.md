# Warm-up

`warmup.py` is the `startupProbe` of every vLLM server whose catalog record has `context.output` (generation models). The chart reads it through the symlink `chart/files/warmup.py`.

It checks `/health` and then sends one control request to `/v1/completions`. The pod becomes ready only when the answer has at least one token, so the Service and the gateway send it no traffic before that. It runs for every new pod and every container restart, including replicas added by KEDA.

## Department prompts

After the control request the probe sends each entry of the chart value `warmupPrompts` to `/v1/chat/completions` with one output token, so the system prompt is already in the KV cache when users arrive. The pod stays out of traffic if any of them fails, and the whole run has 280 seconds.

`render.py` prints this value for one catalog model from an assistants directory (the real instructions are in the private configuration repository). It takes the `cache_salt` and chat template switches from `apps/gateway/`, so the cached prefix matches the requests of the gateway:

```sh
python3 -B serving/warmup/render.py qwen-closed ../ai-platform-config/assistants > warmup-qwen-closed.yaml
```

The output is JSON, which Helm reads as a values file. The prompts are visible in the pod specification.

`prod/<model>.yaml` holds the prompts of the demo assistants for every prod record, printed with `--by-group`: the groups of an assistant pick the record and its gateway route, whatever model the assistant names for `local`. The real instructions replace these files from the private configuration repository. Regenerate after a change of `assistants/` or `apps/gateway/`:

```sh
for model in deepseek qwen-closed qwen-shared; do
  python3 -B serving/warmup/render.py --by-group $model assistants > serving/warmup/prod/$model.yaml
done
```

Not covered:

- No prod Application passes `prod/<model>.yaml` yet, so no department prompts are warmed in `prod`.
- Only the default chat template switches are warmed, not the variants. Tool definitions are not sent, so requests with tools may reuse only part of the prefix.
- Closed department prompts are not warmed on `qwen-shared` for the night fallback.
- Embedding models, `llamacpp` and the simulator are checked by `/health` only.

Check: `make test-schedule` (against a fake server; the chart tests need `helm`). Not run against vLLM, so the cache reuse itself is not verified.
