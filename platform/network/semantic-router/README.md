# Semantic cache routers

Five instances of [vLLM Semantic Router](https://github.com/vllm-project/semantic-router/tree/v0.5.0) v0.5.0 in extproc mode, one per department, behind the internal gateway `models-cache` ([the gateway](../../../apps/gateway/README.md#semantic-cache)). Each is the Deployment and Service `semantic-cache-router-<department>` on port 50051 (gRPC without TLS), with the management API on port 8080.

Disabled by default: the chart renders nothing and no profile in `clusters/` installs it.

## Depends on

- The ConfigMaps `semantic-cache-router-<department>`, rendered by `apps/gateway/chart` with `semanticCache.enabled`. A change, such as a new `indexRevision`, reaches the pods through the mounted directory.
- A PersistentVolumeClaim named in `models.existingClaim`, mounted read-only by all five pods (`ReadOnlyMany` or `ReadWriteMany` if they run on several nodes). It must hold, in Hugging Face cache layout, `vllm-sr/Vela-1.0-Encoder-307M-Embedding` at revision `1e57cebf5a7b7fec6e6973f05bbca97c5cca4436`: the routers are offline. For example, on a machine with internet access: `hf download vllm-sr/Vela-1.0-Encoder-307M-Embedding --revision 1e57cebf5a7b7fec6e6973f05bbca97c5cca4436 --cache-dir <volume>`.
- The list of departments and the port equal those of `apps/gateway/semantic-cache.yaml`.

```bash
helm template semantic-router platform/network/semantic-router -n semantic-cache --set enabled=true --set models.existingClaim=<claim>
```

The release namespace is `semantic-cache`, and it must exist before the gateway syncs its ConfigMaps.

## Network

Ingress only from the Envoy pods of the gateway `models-cache` on 50051 and from indexer pods (namespace `indexer`) on 8080. No egress, DNS included: in extproc mode Envoy, not the router, calls the model. The metrics listener is off.

## Management API

The indexer uses it to [flush the cache on reindex](../../../apps/indexer/README.md#semantic-cache-flush). **It has no authentication and no TLS**: the network policy is the only protection. A pod admitted on 8080 has the administrator role on every route, not only the flush: it can read the configuration, cache statistics and the routing records of past requests (ids, models and usage; by the v0.5.0 sources no request or response text by default), flush and invalidate entries, call the classification models, use the file and vector store routes and request configuration changes. The configuration mount is read-only, so a change cannot be written to it; whether the router can still change its running behaviour this way was not checked. A compromised indexer can therefore reach all of this on all five routers.

## Check

`mise exec -- make test-semantic-router` (helm, kyverno).

## Not verified

Nothing ran against the image or a cluster. The command, flags, paths and probes were read from the v0.5.0 sources and its Helm chart; the image configuration could not be downloaded, only its index. In particular:

- the router starts with this configuration, without egress and with a read-only root filesystem;
- the model runtime loads the model from a read-only cache, and no other model is needed;
- the management API starts with these flags and accepts the flush;
- the gRPC health probes, the reload after a ConfigMap change and the memory and CPU figures.
