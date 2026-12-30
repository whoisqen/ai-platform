# Warm-up

`warmup.py` is the `startupProbe` of every vLLM server whose catalog record has `context.output` (generation models). The chart reads it through the symlink `chart/files/warmup.py`.

It checks `/health` and then sends one control request to `/v1/completions`. The pod becomes ready only when the answer has at least one token, so the Service and the gateway send it no traffic before that. It runs for every new pod and every container restart, including replicas added by KEDA.

Not covered: the KV cache of the department system prompts is not filled (the gateway does not add `cache_salt` yet), embedding models, `llamacpp` and the simulator are checked by `/health` only.

Check: `make test-schedule` (against a fake server). Not run against vLLM.
