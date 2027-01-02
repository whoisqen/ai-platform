# Langfuse

Traces of model requests and user ratings (004 T009). Namespace and release `langfuse`. Consumers use `http://langfuse-web.langfuse.svc.cluster.local:3000`.

No profile installs it yet: there is no `clusters/*/apps/langfuse.yaml` until the prerequisites below exist. Nothing here has run on a cluster.

## Parts

| Part | How |
| --- | --- |
| Web, worker, Valkey | Upstream chart `langfuse/langfuse` 2.4.3 (Langfuse 4.106.0), images by digest |
| ClickHouse 26.8 | One-replica `StatefulSet` without Keeper, not clustered |
| PostgreSQL 18 | CloudNativePG `Cluster` `langfuse-db` in namespace `postgres`, as for Keycloak |
| S3 | External: the SeaweedFS next to the cluster in `local`, bucket `langfuse`; bucket `<name>-langfuse` in `prod` |

The upstream chart can also install the other three. They are off: its ClickHouse needs an alpha operator with CRDs, cluster rights and three Keeper pods; its SeaweedFS adds a `ClusterRole`, a hook Job and generated credentials; its PostgreSQL bypasses the operator of the platform. The upstream chart also generates missing passwords at render time, which would change them on every Argo CD sync, so every credential comes from a `Secret`.

## Retention: 30 days

The `langfuse-retention` CronJob runs hourly and does both:

- `files/clickhouse-ttl.sh` sets `TTL <time column> + INTERVAL 30 DAY` on each data table. It is repeated because Langfuse creates the tables at start and later migrations recreate some. A `MergeTree` table that the script does not know makes the job fail; the list is for Langfuse 4.106.0 and must be checked on every upgrade. `observations_batch_staging` already expires after 48 hours.
- `files/s3-lifecycle.sh` creates the bucket if needed and expires every object after 30 days, old versions after one more day. It replaces all rules of the bucket, so the bucket must not hold anything else. `prod` turns this step off (`retention.s3Lifecycle.enabled: false`): there OpenTofu owns the bucket `<name>-langfuse` and its rules ([langfuse.tf](../../../infra/modules/storage/langfuse.tf)).

ClickHouse system logs record query texts, so they are removed, except `system.query_log`, which Langfuse 4.106.0 polls in its background migrations; it is kept for one day.

Not covered: PostgreSQL. Prompts, datasets and their items, comments, users and API keys stay until somebody deletes them. `langfuse-db` is not in the backup list of 004 T020; adding it would keep copies for up to 8 weeks.

## Access

- No ingress. Only Envoy of the `models` gateway and LibreChat reach port 3000.
- Sign-up is disabled and no user, organization or project is created, so nobody can sign in yet.
- Telemetry is off; AI features are not configured.
- Nothing has a service account token, `Role` or `ClusterRole`.

## Prerequisites

`Secret`s created outside Git (S12 in [secrets.md](../../../docs/secrets.md)). Passwords of ClickHouse and Valkey go into URLs, so use letters and digits only.

| Secret (namespace `langfuse`) | Keys |
| --- | --- |
| `langfuse-core` | `salt`, `encryption-key` (64 hex characters), `nextauth-secret` |
| `langfuse-db` (type `kubernetes.io/basic-auth`) | `username` (`langfuse`), `password` |
| `langfuse-clickhouse` | `password` |
| `langfuse-redis` | `default` |
| `langfuse-s3` | `access-key-id`, `secret-access-key`: read, write, delete and list in the bucket |
| `langfuse-s3-lifecycle` (not in `prod`) | `access-key-id`, `secret-access-key`: create the bucket and set its lifecycle rules |

The same `langfuse-db` `Secret` is also needed in namespace `postgres`.

Also needed:

- both S3 identities in `scripts/local/s3.sh` (the local storage has none for this bucket);
- a sign-in method (Keycloak client) and the first project with its API keys for the gateway and LibreChat;
- the real storage address, bucket and region for `prod`: `values-prod.yaml` holds invented ones. `local-lite` and `ci` repeat the local address (`scripts/local/s3.sh address`) so that their renders work; `local-lite` is meant to run without Langfuse.

Open points: the web and worker containers have a writable root file system, and no limit is based on measurements.

## Check

Without a cluster (needs `helm`, `kubeconform`, `kyverno`, `openssl`, PyYAML and access to the chart repository):

```bash
PATH="$(dirname "$(mise which helm)"):$PATH" tests/observability/langfuse_test.sh
tests/network/monitoring_test.sh
```

Not verified: startup of any pod, the migrations, the TTL statements against a real ClickHouse, expiry by a real S3, the S3 rights and the network policies on a live cluster.
