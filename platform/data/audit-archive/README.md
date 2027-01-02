# Action log archive job

A daily CronJob that runs `audit archive` of [apps/mcp-servers](../../../apps/mcp-servers/README.md): days older than 30 leave PostgreSQL for `audit/` in the backup bucket as zstd files, and archives are deleted 355 days after the action (007 T050). The bucket rule for `audit/` in `infra/modules/storage/retention.tf` is the backstop.

**No profile installs the chart yet, and the CronJob is off until `enabled: true`.** It needs the action log database (`audit-db`, not declared), a published `mcp-servers` image, the Secret `audit-archive` in the namespace `mcp` and a storage account that may list, read, write and delete versions under `audit/`. That account does not exist: the backup writer group may only upload, and only under the backup prefixes.

Check: `make test-audit-archive` renders the chart with test values. Not verified: the job in a cluster, and the storage of Nebius.
