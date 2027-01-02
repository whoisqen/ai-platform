# Log collector and access log

Vector 0.64.0 as a DaemonSet, namespace `log-collector` (004 T006, T010). It ships pod logs to Loki and the access log of the model gateway to S3, where it is kept for 12 months (FR-011). Own templates instead of the Vector chart: its agent role mounts `/var/log`, `/var/lib`, `/proc` and `/sys` of the node.

## What is read

Only the files listed in [files/vector.yaml](files/vector.yaml), from `/var/log/pods`:

- the `envoy` container of the gateway pods: access log records only;
- `argocd`, `cert-manager`, `external-secrets`, `keda`, `kyverno` and the two gateway controllers.

Everything else is not collected: chat, MCP servers, models, databases, OpenBao, monitoring and the external processor of the gateway. A new component is added only after checking that it logs no texts.

## Access log format

Set on the gateway Envoy proxy in [apps/gateway/chart/templates/gateway.yaml](../../../apps/gateway/chart/templates/gateway.yaml): JSON on stdout with `start_time`, `stream_id`, `route`, `upstream_cluster`, `response_code`, `response_flags`, `duration_ms`, `bytes_received`, `bytes_sent`.

Envoy sets every value. Path, query, headers, request ID, model name and body are left out, because a client chooses their content. The collector rebuilds each record from these nine fields and drops every other line.

## Storage

Objects `access-log/YYYY/MM/DD/*.log.gz` in a bucket of their own. A record is current for 12 months; the bucket is versioned, so its data is removed up to 12 months after that. The long noncurrent period also protects records that an uploader overwrites. The buckets:

- prod: `nebius_storage_v1_bucket.access_log` in [infra/modules/storage/access-log.tf](../../../infra/modules/storage/access-log.tf);
- local: bucket `access-log` of `scripts/local/s3.sh`, identity `logger` with `s3:PutObject` only.

The upload is on in `values-prod.yaml`, with the placeholder name `storage.example.invalid` and bucket `example-access-log`; the real ones come from the private configuration repository. There `ExternalSecret` `access-log-s3` reads `secret/log-collector/access-log-s3` of OpenBao. It is off (`s3.enabled: false`) in the other profiles. To turn it on, create the Secret `access-log-s3` in `log-collector` with keys `access-key-id` and `secret-access-key`, and set `s3.enabled`, `s3.endpoint`, `s3.bucket`, `s3.cidrs` and `s3.port` (local: `http://10.5.0.232:8333`, `access-log`, `10.5.0.232/32`, `8333`).

## Access

- No service account token and no Kubernetes API access.
- Runs as root without capabilities, with `/var/log/pods` read-only and `/var/lib/log-collector` writable. Pod policy exception `log-collector` in `clusters/*/policies.yaml`; the namespace has the `privileged` Pod Security level.
- Network: DNS, Loki port 3100 and, when set, the storage address. No ingress. Loki has one port and no authentication, so the collector could also read and delete there.

## Not done

- No user or department: the gateway sends no verified identity header yet (see 004 T032). The log shows what happened, not who did it.
- No alert when the collector stops or the upload fails. Records that the kubelet rotates away before they are read are lost.
- Components outside the gateway (chat, MCP servers) have no access log here. The action log of agents is separate (007 T050, `apps/mcp-servers/internal/audit/`).

## Check

`make test-log-collector` (helm, kyverno and Docker; no cluster) validates the Vector configuration in the pinned image, feeds it pod log lines and checks that texts do not pass. With `AIP_CONTAINER=1` it also uploads to a throwaway SeaweedFS started by `s3.sh` and to Loki. `make test-access-log` checks the format in the gateway chart. Nothing was run on a cluster: the pod names and container names in the file list, reading the node files and the network directions are not verified.
