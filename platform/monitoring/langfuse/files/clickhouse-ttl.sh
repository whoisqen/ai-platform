#!/bin/sh
# Sets the retention TTL on the Langfuse tables of ClickHouse; migrations create and recreate them, so it runs repeatedly.
set -eu


# The credentials go through stdin, not the process arguments.
query() {
  printf 'header = "X-ClickHouse-User: %s"\nheader = "X-ClickHouse-Key: %s"\n' "$CLICKHOUSE_USER" "$CLICKHOUSE_PASSWORD" |
    curl -sS --fail-with-body --max-time 300 -K - --data-binary "$1" "$CLICKHOUSE_URL/"
}

# The time column of every table of Langfuse 4.106.0 that holds data.
column() {
  case $1 in
    traces | scores | audit_logs) echo timestamp ;;
    observations | events_full | events_core) echo start_time ;;
    blob_storage_file_log | dataset_run_items_rmt | topics) echo created_at ;;
    topic_facet_summaries | topic_assignments | topic_assignments_by_trace) echo unit_start_time ;;
    billable_events) echo ingested_at ;;
    *) return 1 ;;
  esac
}

tables=$(query "SELECT name, engine_full FROM system.tables WHERE database = '$CLICKHOUSE_DB' AND engine LIKE '%MergeTree' FORMAT TSV")
[ -n "$tables" ] || { echo "clickhouse-ttl: no tables yet, the migrations have not run" >&2; exit 1; }

tab=$(printf '\t')
unknown=
while IFS=$tab read -r name engine; do
  case $name in
    # Expires after 48 hours already; the migration versions hold no user data.
    observations_batch_staging | schema_migrations) continue ;;
  esac
  if ! time=$(column "$name"); then
    unknown="$unknown $name"
    continue
  fi
  if printf '%s\n' "$engine" | grep -Eq "TTL toDateTime\($time\) \+ (toIntervalDay\($RETENTION_DAYS\)|INTERVAL $RETENTION_DAYS DAY)( |$)"; then
    continue
  fi
  query "ALTER TABLE $CLICKHOUSE_DB.$name MODIFY TTL toDateTime($time) + INTERVAL $RETENTION_DAYS DAY"
  echo "clickhouse-ttl: $name expires after $RETENTION_DAYS days"
done <<TABLES
$tables
TABLES

[ -z "$unknown" ] || { echo "clickhouse-ttl: tables without a retention rule:$unknown" >&2; exit 1; }
