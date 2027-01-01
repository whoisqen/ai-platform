# Access log

Access log without request or response texts, to be kept for 12 months in S3 (004 T010, FR-011). **Only the format is done: nothing collects or stores the log yet.**

## Format

Set on the gateway Envoy proxy in [apps/gateway/chart/templates/gateway.yaml](../../../apps/gateway/chart/templates/gateway.yaml): JSON on stdout with `start_time`, `stream_id`, `route`, `upstream_cluster`, `response_code`, `response_flags`, `duration_ms`, `bytes_received`, `bytes_sent`.

Envoy sets every value. Path, query, headers, request ID, model name and body are left out, because a client chooses their content. The default format of Envoy Gateway is replaced, not extended.

## Not done

- No user or department: the gateway sends no verified identity header yet (see 004 T032). Without it the log shows what happened, not who did it.
- No collector, so the log lives only as long as the container log.
- No S3 bucket or prefix and no 12-month lifecycle rule. It needs a bucket that the collector can only upload to, separate from database backups.
- Other components (chat, MCP servers) are not covered. The action log of agents is separate (007 T050, `apps/mcp-servers/internal/audit/`).

## Check

`make test-access-log` reads the chart template only. It was not rendered with helm, not validated against the CRD and not run on a cluster.
