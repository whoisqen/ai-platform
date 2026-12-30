# Low prefix cache hit ratio (`model.cache_hit_ratio`)

The alert means that for 30 minutes a model has reused less of its prompts than the target: 80% for the coding agent (`deepseek`) and 40% for the chat (`qwen-shared`, `qwen-closed`).

1. Check whether replicas changed: a new replica starts with an empty cache (`kubectl -n models get deployment,hpa`).
2. Check that prompts keep the order of [prompt-order.md](../../serving/prompt-order.md): a changing part near the start stops reuse.
3. Check that clients send `x-conversation-id`: without it the gateway cannot return a conversation to its replica.
4. Check KV cache pressure with `vllm:kv_cache_usage_perc`: a full cache evicts prefixes early.

The alert closes by itself when the ratio is back above the target. The targets are not yet measured on a GPU.
